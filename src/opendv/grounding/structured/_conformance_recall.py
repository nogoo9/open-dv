"""Enterprise Hub conformance recall, top-5 scoring, and port KnowledgeItem builders (Layer-2a)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Final

from opendv.grounding.kernel._lexical_config import load_conformance_hold_threshold
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured import steward_context as sc
from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.grounding import (
    ColumnEvidence,
    InferredValueProfile,
    SemanticContext,
    TableEvidence,
)
from opendv.models.grounding_spi import KnowledgeItem, RecallHit

_EXPECTED_TYPE_TO_PORTABLE: Final[dict[str, str]] = {
    "string": "UTF8_STRING",
    "integer": "INT64",
    "number": "FLOAT64",
    "decimal": "DECIMAL",
    "boolean": "BOOLEAN",
    "date": "DATE32",
    "timestamp": "TIMESTAMP_UTC_US",
}
_TYPE_FAMILIES: Final[dict[str, str]] = {
    "INT32": "int",
    "INT64": "int",
    "FLOAT64": "num",
    "DECIMAL": "num",
    "UTF8_STRING": "str",
    "UUID": "str",
    "DATE32": "time",
    "TIMESTAMP_UTC_US": "time",
    "BOOLEAN": "bool",
}


@dataclass(frozen=True, slots=True)
class ConformanceHubCandidate:
    """Ranked Enterprise Hub conformance candidate scored via 0.45*bm25 + 0.35*fibo + 0.20*shape."""

    hub_name: str
    concept_uri: str
    glossary_label: str
    contract_epoch: int
    owner_project_id: str
    score: float
    bm25_score: float
    fibo_score: float
    shape_score: float
    canonical_bk_types: tuple[str, ...]
    is_mounted: bool = False
    exported_port_names: tuple[str, ...] = ()
    is_homonym_conflict: bool = False
    needs_steward_hold: bool = False


def collect_active_conformance_contracts(
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[tuple[EnterpriseHubContractSpec, bool, tuple[str, ...]]]:
    """Collect active EnterpriseHubContractSpecs deduplicated by hub_name."""
    if conformance_pack is None and not mounted_contracts and not logical_ports:
        return []
    ports_by_entity: dict[str, set[str]] = {}
    for lp in logical_ports:
        ports_by_entity.setdefault(lp.entity_name, set()).add(lp.port_view_name)
    entries: dict[
        str, tuple[tuple[int, int, int], EnterpriseHubContractSpec, bool, set[str]]
    ] = {}

    def _add(hc: EnterpriseHubContractSpec, mounted: bool, extra_ports: Sequence[str]) -> None:
        if hc.status == "SUPERSEDED":
            return
        rank = (1 if hc.status == "ACTIVE" else 0, hc.contract_epoch, 1 if mounted else 0)
        pnames = {lp.port_view_name for lp in hc.exported_ports} | set(extra_ports)
        pnames |= ports_by_entity.get(hc.hub_name, set())
        prev = entries.get(hc.hub_name)
        if prev is None or rank > prev[0]:
            entries[hc.hub_name] = (
                rank,
                hc,
                mounted or (prev[2] if prev else False),
                pnames | (prev[3] if prev else set()),
            )
        else:
            prev[3].update(pnames)

    if conformance_pack is not None:
        for hc in conformance_pack.hubs:
            _add(hc, False, ())
    for mc in mounted_contracts:
        if mc.hub_contract is not None:
            _add(mc.hub_contract, True, [lp.port_view_name for lp in mc.logical_ports])
    return [
        (hc, mnt, tuple(sorted(pnames)))
        for _, hc, mnt, pnames in sorted(entries.values(), key=lambda x: x[1].hub_name)
    ]


def _canonical_bk_types(hc: EnterpriseHubContractSpec) -> tuple[str, ...]:
    gl = hc.grain_lock
    if gl.canonical_bk_tuple:
        return tuple(str(gl.bk_types.get(k, "UTF8_STRING")) for k in gl.canonical_bk_tuple)
    if gl.bk_types:
        return tuple(str(gl.bk_types[k]) for k in sorted(gl.bk_types))
    exp = _EXPECTED_TYPE_TO_PORTABLE.get(hc.glossary_term.expected_type or "")
    return (exp,) if exp else ("UTF8_STRING",)


def _type_compat_score(actual: str, expected: str) -> float:
    if actual == expected or (actual.startswith("DECIMAL") and expected.startswith("DECIMAL")):
        return 1.0
    if _TYPE_FAMILIES.get(actual) and _TYPE_FAMILIES.get(actual) == _TYPE_FAMILIES.get(expected):
        return 0.7
    return 0.0


def _norm_toks(text: str) -> list[str]:
    return [sc._singularize(t) for t in sc.split_ident_tokens(text) if len(t) >= 2]


def _score_bm25_channel(
    tbl: TableEvidence,
    group_cols: Sequence[ColumnEvidence],
    hc: EnterpriseHubContractSpec,
    source: KnowledgeSource | None,
) -> float:
    q_parts = [
        tbl.table_name,
        *(c.column_name for c in group_cols),
        tbl.catalog_description or "",
        *(c.catalog_description or "" for c in group_cols),
        *(c.steward_note or "" for c in group_cols),
    ]
    q_toks = [t for p in q_parts if p for t in _norm_toks(p)]
    q_set = set(q_toks)
    gt = hc.glossary_term
    doc_parts = [
        hc.hub_name.removeprefix("hub_"),
        gt.label,
        *gt.aliases,
        *hc.grain_lock.canonical_bk_tuple,
        gt.definition,
    ]
    d_set = {t for p in doc_parts if p for t in _norm_toks(p)}
    lbl_toks = set(_norm_toks(gt.label)) | set(_norm_toks(hc.hub_name.removeprefix("hub_")))
    alias_toks = {t for a in gt.aliases for t in _norm_toks(a)}
    tok_score = 0.0
    if q_set and d_set:
        weighted_hits = sum(
            (1.6 if t in lbl_toks else (1.3 if t in alias_toks else 0.7))
            for t in (q_set & d_set)
        )
        norm = max(1.0, 1.3 * max(1, len(lbl_toks | (q_set & lbl_toks))) + 0.5 * len(q_set))
        tok_score = min(1.0, weighted_hits / norm)
    src_score = 0.0
    if source is not None and hc.concept_uri and q_toks:
        src_score = min(1.0, max(0.0, float(source.score(" ".join(q_toks[:12]), hc.concept_uri))))
    return round(max(tok_score, src_score), 6)


def _score_fibo_channel(
    hc: EnterpriseHubContractSpec,
    source: KnowledgeSource | None,
    anchor_uris: AbstractSet[str],
    candidate_uris: AbstractSet[str],
    anchor_labels: AbstractSet[str],
) -> float:
    all_uris = set(anchor_uris) | set(candidate_uris)
    target_uris = {
        u
        for u in (hc.concept_uri, hc.glossary_term.identifies, hc.glossary_term.domain_entity)
        if u
    }
    if target_uris & all_uris:
        return 1.0
    if source is not None and all_uris and target_uris:
        tgt_ancs = {a for tu in target_uris for a in source.get_ancestors(tu, max_depth=8)}
        for u in all_uris:
            u_ancs = set(source.get_ancestors(u, max_depth=8))
            if (target_uris & u_ancs) or (u in tgt_ancs):
                return 0.85
            if tgt_ancs & u_ancs:
                return 0.60
    lbl_low = hc.glossary_term.label.strip().lower()
    if lbl_low and (
        lbl_low in anchor_labels
        or any(a.strip().lower() in anchor_labels for a in hc.glossary_term.aliases)
    ):
        return 0.50
    return 0.0


def _score_shape_channel(
    group_cols: Sequence[ColumnEvidence],
    profs: Mapping[str, InferredValueProfile],
    hc: EnterpriseHubContractSpec,
) -> float:
    if not group_cols:
        return 0.0
    bk_types = _canonical_bk_types(hc)
    arity_score = (
        1.0
        if len(group_cols) == len(bk_types)
        else max(0.25, 1.0 - 0.35 * abs(len(group_cols) - len(bk_types)))
    )
    type_scores: list[float] = []
    pattern_scores: list[float] = []
    vid = hc.glossary_term.validator_id
    allowed = {v.strip().casefold() for v in hc.glossary_term.allowed_values if v.strip()}
    w_lens = [
        len(str(val)) for wv in hc.witness_vectors for val in wv.inputs.values() if str(val)
    ]
    w_min, w_max = (min(w_lens), max(w_lens)) if w_lens else (None, None)

    for idx, col in enumerate(group_cols):
        prof = profs.get(col.column_name)
        if prof is None:
            continue
        exp_t = bk_types[min(idx, len(bk_types) - 1)]
        act_t = str(
            prof.inferred_logical_type
            if prof.inferred_logical_type != "unknown"
            else prof.declared_logical_type
        )
        type_scores.append(_type_compat_score(act_t, exp_t))
        sh = prof.shape
        if prof.pii_tags or sh.pii_suppressed:
            continue
        col_pat = 0.7 if sh.distinct_ratio >= 0.85 else 0.4
        if vid and vid in sh.structural_patterns:
            col_pat = max(col_pat, float(sh.structural_patterns[vid]))
        if allowed and sh.observed_enum_values:
            hits = sum(1 for v in sh.observed_enum_values if str(v).strip().casefold() in allowed)
            col_pat = max(col_pat, hits / max(1, len(sh.observed_enum_values)))
        if (
            w_min is not None
            and w_max is not None
            and sh.length_min is not None
            and sh.length_max is not None
            and sh.length_min >= max(0, w_min - 2)
            and sh.length_max <= w_max + 2
        ):
            col_pat = max(col_pat, 0.90)
        pattern_scores.append(col_pat)

    t_avg = sum(type_scores) / len(type_scores) if type_scores else 0.5
    p_avg = sum(pattern_scores) / len(pattern_scores) if pattern_scores else t_avg
    return round(min(1.0, max(0.0, 0.30 * arity_score + 0.45 * t_avg + 0.25 * p_avg)), 6)


def rank_conformance_hub_candidates(
    tbl: TableEvidence,
    group_cols: Sequence[ColumnEvidence],
    profs: Mapping[str, InferredValueProfile],
    *,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
    source: KnowledgeSource | None = None,
    anchor_uris: AbstractSet[str] = frozenset(),
    candidate_uris: AbstractSet[str] = frozenset(),
    anchor_labels: AbstractSet[str] = frozenset(),
    top_k: int = 5,
) -> list[ConformanceHubCandidate]:
    """Rank top-5 Enterprise Hub candidates via 0.45*bm25 + 0.35*fibo + 0.20*shape."""
    contracts = collect_active_conformance_contracts(
        conformance_pack, mounted_contracts, logical_ports
    )
    if not contracts:
        return []
    raw: list[ConformanceHubCandidate] = []
    for hc, is_mounted, port_names in contracts:
        bm25 = _score_bm25_channel(tbl, group_cols, hc, source)
        fibo = _score_fibo_channel(hc, source, anchor_uris, candidate_uris, anchor_labels)
        shape = _score_shape_channel(group_cols, profs, hc)
        combined = round(min(1.0, max(0.0, 0.45 * bm25 + 0.35 * fibo + 0.20 * shape)), 6)
        raw.append(
            ConformanceHubCandidate(
                hub_name=hc.hub_name,
                concept_uri=hc.concept_uri,
                glossary_label=hc.glossary_term.label,
                contract_epoch=hc.contract_epoch,
                owner_project_id=hc.owner_project_id,
                score=combined,
                bm25_score=bm25,
                fibo_score=fibo,
                shape_score=shape,
                canonical_bk_types=_canonical_bk_types(hc),
                is_mounted=is_mounted,
                exported_port_names=port_names,
            )
        )
    raw.sort(key=lambda c: (-c.score, -c.contract_epoch, c.hub_name))
    top = raw[: max(1, top_k)]
    by_shape: dict[tuple[str, ...], list[ConformanceHubCandidate]] = {}
    for c in top:
        if c.shape_score >= 0.65:
            by_shape.setdefault(c.canonical_bk_types, []).append(c)
    hold_cutoff = float(load_conformance_hold_threshold())
    homonym_hubs: set[str] = set()
    for grp in by_shape.values():
        distinct_uris = {c.concept_uri or c.hub_name for c in grp}
        if len(distinct_uris) >= 2 and (
            grp[0].score - grp[1].score < 0.15
            or (grp[0].score < hold_cutoff and grp[0].bm25_score < 0.60)
        ):
            homonym_hubs.update(c.hub_name for c in grp)
    out: list[ConformanceHubCandidate] = []
    for c in top:
        is_hom = c.hub_name in homonym_hubs or (
            c.shape_score >= 0.70 and c.fibo_score < 0.35 and c.bm25_score < 0.50
        )
        out.append(
            replace(
                c,
                is_homonym_conflict=is_hom,
                needs_steward_hold=(c.score < hold_cutoff) or is_hom,
            )
        )
    return out


def build_conformance_knowledge_items(
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> dict[str, KnowledgeItem]:
    """Project active conformance hubs and logical ports into KnowledgeItems for Stage-1 recall."""
    items: dict[str, KnowledgeItem] = {}
    for hc, _, port_names in collect_active_conformance_contracts(
        conformance_pack, mounted_contracts, logical_ports
    ):
        eid = hc.concept_uri or f"urn:opendv:conformance:{hc.hub_name}"
        gt = hc.glossary_term
        aliases = list(
            dict.fromkeys([hc.hub_name, hc.hub_name.removeprefix("hub_"), *gt.aliases, *port_names])
        )
        items[eid] = KnowledgeItem(
            entry_id=eid,
            label=gt.label,
            entry_kind="glossary_term",
            definition=gt.definition,
            aliases=aliases,
            neighborhood_links={"domain": [eid], "identified_entity_uris": [eid]},
            semantic_context=SemanticContext(
                archetype="entity",
                domain_entity_uri=eid,
                identified_entity_uri=eid,
                identifier_scope=gt.identifier_scope or "enterprise_sor",
            ),
            metadata={
                "hub_name": hc.hub_name,
                "contract_epoch": hc.contract_epoch,
                "owner_project_id": hc.owner_project_id,
                "canonical_bk_tuple": list(hc.grain_lock.canonical_bk_tuple),
                "exported_ports": list(port_names),
            },
        )
    for lp in logical_ports:
        peid = f"urn:opendv:port:{lp.upstream_project_id}:{lp.port_view_name}"
        items.setdefault(
            peid,
            KnowledgeItem(
                entry_id=peid,
                label=lp.port_view_name,
                entry_kind="glossary_term",
                definition=f"Published upstream port for {lp.entity_name}.",
                aliases=list(
                    dict.fromkeys([lp.entity_name, *(f.name for f in lp.exposed_fields)])
                ),
                semantic_context=SemanticContext(archetype="entity"),
                metadata={
                    "port_view_name": lp.port_view_name,
                    "upstream_project_id": lp.upstream_project_id,
                    "entity_name": lp.entity_name,
                },
            ),
        )
    return items


def recall_conformance_hits(
    query: str,
    items: Mapping[str, KnowledgeItem],
    *,
    entry_kinds: AbstractSet[str] | None = None,
    top_k: int = 25,
) -> list[RecallHit]:
    """Recall matching conformance KnowledgeItems by lexical token overlap."""
    if not items or not query.strip():
        return []
    q_toks = set(sc.split_ident_tokens(query))
    if not q_toks:
        return []
    hits: list[RecallHit] = []
    for eid, it in items.items():
        if entry_kinds is not None and it.entry_kind not in entry_kinds:
            continue
        it_toks = set(sc.split_ident_tokens(" ".join([it.label, *it.aliases])))
        if not (overlap := q_toks & it_toks):
            continue
        sc_val = min(1.0, len(overlap) / max(1, len(q_toks | it_toks) * 0.6))
        hits.append(
            RecallHit(
                entry_id=eid,
                label=it.label,
                entry_kind=it.entry_kind,
                raw_score=Decimal(f"{sc_val:.4f}"),
                origin_source_id="enterprise_conformance",
                origin_kind="reference_standard",
            )
        )
    hits.sort(key=lambda h: (-h.raw_score, h.entry_id))
    return hits[: max(0, top_k)]


__all__ = [
    "ConformanceHubCandidate",
    "build_conformance_knowledge_items",
    "collect_active_conformance_contracts",
    "rank_conformance_hub_candidates",
    "recall_conformance_hits",
]

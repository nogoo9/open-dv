"""Dependency-closed <=200-table IR slicing helpers for DuckDbProverAdapter (D16).

Strictly Layer 2a: imports only opendv.models, stdlib, and sql_compiler._ddl_common.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.ontology import GraphAOntology
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.sql_compiler._ddl_common import is_pit_bridge_excluded, planned_exclusion_sets

MICRO_BATCH_TABLE_LIMIT = 200
BatchKind = Literal["full", "hub_star", "hub_sat_feeder", "z3_z4_closure", "standalone"]
CqResolverFn = Callable[[CompetencyQuestionSpec, GraphAOntology, CertifiedVaultIR], Any]


@dataclass(frozen=True, slots=True)
class MicroBatch:
    """Single dependency-sliced CertifiedVaultIR batch bounded to <=200 Bronze tables."""

    batch_id: str
    kind: BatchKind
    ir: CertifiedVaultIR
    table_ids: tuple[str, ...]
    anchor_hubs: tuple[str, ...] = ()
    cq_ids: tuple[str, ...] = ()
    truncated_entities: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class MicroBatchPlan:
    """Micro-batch plan plus CQ classification for carried-forward/deferred/invalid CQs."""

    batches: tuple[MicroBatch, ...]
    is_sliced: bool
    high_fan_in_hubs: tuple[str, ...]
    carried_forward_cq_ids: tuple[str, ...] = ()
    deferred_cq_ids: tuple[str, ...] = ()
    invalid_cq_ids: tuple[str, ...] = ()
    deferred_z3_objects: tuple[str, ...] = ()


@dataclass(slots=True)
class EntSet:
    """Mutable entity and source-table set representing one batch or closure."""

    hubs: set[str] = field(default_factory=set)
    links: set[str] = field(default_factory=set)
    sats: set[str] = field(default_factory=set)
    pits: set[str] = field(default_factory=set)
    bvs: set[str] = field(default_factory=set)
    marts: set[str] = field(default_factory=set)
    tables: set[str] = field(default_factory=set)

    def names(self) -> set[str]:
        return self.hubs | self.links | self.sats | self.pits | self.bvs | self.marts

    def contains(self, other: EntSet) -> bool:
        return (
            other.hubs <= self.hubs and other.links <= self.links and other.sats <= self.sats
            and other.pits <= self.pits and other.bvs <= self.bvs and other.marts <= self.marts
        )

    def merge(self, other: EntSet) -> None:
        self.hubs |= other.hubs
        self.links |= other.links
        self.sats |= other.sats
        self.pits |= other.pits
        self.bvs |= other.bvs
        self.marts |= other.marts
        self.tables |= other.tables


PlanEntry = tuple[str, BatchKind, EntSet, tuple[str, ...]]


@dataclass(slots=True)
class IrIndex:
    """Indexed active entities and high-fan-in Hubs for micro-batch planning."""

    bronze_tids: set[str]
    hubs: dict[str, Any]
    links: dict[str, Any]
    sats: dict[str, Any]
    pits: dict[str, Any]
    bvs: dict[str, Any]
    marts: dict[str, Any]
    sats_by_p: dict[str, list[Any]]
    links_by_h: dict[str, list[Any]]
    hfi: set[str] = field(default_factory=set)

    def btids(self, obj: Any) -> list[str]:
        return sorted(sb.table_id for sb in obj.source_bindings if sb.table_id in self.bronze_tids)


def chunks(items: Sequence[str], cap: int) -> list[list[str]]:
    """Split items into contiguous slices of size <= max(1, cap)."""
    step = max(1, cap)
    return [list(items[i : i + step]) for i in range(0, len(items), step)] if items else []


def _filt_bindings(sbs: Sequence[Any], tids: set[str]) -> list[Any]:
    return [sb for sb in sbs if sb.table_id in tids]


def slice_ir(ir: CertifiedVaultIR, ent: EntSet) -> CertifiedVaultIR:
    """Project CertifiedVaultIR down to the entities and Bronze tables in ent."""
    t = ent.tables
    return ir.model_copy(update={
        "bronze_tables": [b for b in ir.bronze_tables if b.source_table_id in t],
        "staging_views": [s for s in ir.staging_views if s.source_table_id in t],
        "hubs": [
            h.model_copy(update={"source_bindings": _filt_bindings(h.source_bindings, t)})
            for h in ir.hubs if h.hub_name in ent.hubs
        ],
        "links": [
            k.model_copy(update={"source_bindings": _filt_bindings(k.source_bindings, t)})
            for k in ir.links if k.link_name in ent.links
        ],
        "satellites": [
            s.model_copy(update={"source_bindings": _filt_bindings(s.source_bindings, t)})
            if s.source_bindings else s
            for s in ir.satellites if s.sat_name in ent.sats and s.source_table_id in t
        ],
        "pit_bridges": [p for p in ir.pit_bridges if p.object_name in ent.pits],
        "business_rule_sats": [b for b in ir.business_rule_sats if b.sat_name in ent.bvs],
        "information_marts": [m for m in ir.information_marts if m.view_name in ent.marts],
        "column_triage": [ct for ct in ir.column_triage if ct.table_id in t],
    })


def truncated_entities_for(
    ir: CertifiedVaultIR, ent: EntSet, bronze_tids: set[str]
) -> frozenset[str]:
    """Return Hub/Link names in ent whose Bronze source_bindings were sliced out."""
    out: set[str] = set()
    for h in ir.hubs:
        if h.hub_name in ent.hubs and not (
            {sb.table_id for sb in h.source_bindings if sb.table_id in bronze_tids} <= ent.tables
        ):
            out.add(h.hub_name)
    for lk in ir.links:
        if lk.link_name in ent.links and not (
            {sb.table_id for sb in lk.source_bindings if sb.table_id in bronze_tids} <= ent.tables
        ):
            out.add(lk.link_name)
    return frozenset(out)


def z3_closure(name: str, ix: IrIndex, max_tables: int) -> EntSet:
    """Collect minimal Z0..Z4 dependency closure rooted at a PIT/Bridge/BV/Mart."""
    out, seen = EntSet(), set[str]()

    def _visit(en: str) -> None:
        if en in seen:
            return
        seen.add(en)
        if (m := ix.marts.get(en)) is not None:
            out.marts.add(en)
            for nxt in (m.root_entity, *m.joined_entities):
                _visit(nxt)
        elif (bv := ix.bvs.get(en)) is not None:
            out.bvs.add(en)
            for nxt in (bv.parent_name, *(inp.entity_name for inp in bv.inputs)):
                _visit(nxt)
        elif (pb := ix.pits.get(en)) is not None:
            out.pits.add(en)
            for nxt in (
                pb.root_hub,
                *pb.target_satellites_or_links,
                *(h.link_name for h in pb.hops),
                *((pb.recursive_hal_link,) if pb.recursive_hal_link else ()),
            ):
                _visit(nxt)
        elif (sat := ix.sats.get(en)) is not None:
            out.sats.add(en)
            if sat.source_table_id in ix.bronze_tids:
                out.tables.add(sat.source_table_id)
            _visit(sat.parent_name)
        elif (lk := ix.links.get(en)) is not None:
            out.links.add(en)
            lt = ix.btids(lk)
            out.tables.update(lt if len(lt) <= max_tables else lt[:1])
            for p in lk.participants:
                _visit(p.hub_name)
        elif (h := ix.hubs.get(en)) is not None:
            out.hubs.add(en)
            ht = ix.btids(h)
            if en not in ix.hfi and len(ht) <= max_tables:
                out.tables.update(ht)

    _visit(name)
    for hn in sorted(out.hubs):
        ht = ix.btids(ix.hubs[hn])
        if ht and not (set(ht) & out.tables):
            out.tables.add(ht[0])
    return out


def pack_entries(entries: Sequence[PlanEntry], max_tables: int) -> list[PlanEntry]:
    """Greedily bin-pack same-kind entries without exceeding max_tables Bronze tables."""
    packed: list[PlanEntry] = []
    for bid, kind, ent, anc in entries:
        if (not ent.tables and not ent.names()) or len(ent.tables) > max_tables:
            continue
        for i, (pid, pkind, pent, panc) in enumerate(packed):
            if pkind == kind and len(pent.tables | ent.tables) <= max_tables:
                pent.merge(ent)
                packed[i] = (pid, pkind, pent, tuple(sorted(set(panc) | set(anc))))
                break
        else:
            cp = EntSet()
            cp.merge(ent)
            packed.append((bid, kind, cp, tuple(sorted(set(anc)))))
    return packed


def build_index(ir: CertifiedVaultIR, bronze_tids: set[str], max_tables: int) -> IrIndex:
    """Index active entities and flag Hubs whose star exceeds max_tables tables."""
    ph, el, es = planned_exclusion_sets(ir)
    ix = IrIndex(
        bronze_tids=bronze_tids,
        hubs={h.hub_name: h for h in ir.hubs if h.hub_name not in ph},
        links={k.link_name: k for k in ir.links if k.link_name not in el},
        sats={s.sat_name: s for s in ir.satellites if s.sat_name not in es},
        pits={p.object_name: p for p in ir.pit_bridges if not is_pit_bridge_excluded(p, ph, el)},
        bvs={b.sat_name: b for b in ir.business_rule_sats},
        marts={m.view_name: m for m in ir.information_marts if m.root_entity not in (ph | el | es)},
        sats_by_p={}, links_by_h={},
    )
    for s in sorted(ix.sats.values(), key=lambda x: x.sat_name):
        ix.sats_by_p.setdefault(s.parent_name, []).append(s)
    for lk in sorted(ix.links.values(), key=lambda x: x.link_name):
        for p in lk.participants:
            ix.links_by_h.setdefault(p.hub_name, []).append(lk)
    for hn in sorted(ix.hubs):
        st = set(ix.btids(ix.hubs[hn]))
        st.update(
            s.source_table_id
            for s in ix.sats_by_p.get(hn, ())
            if s.source_table_id in bronze_tids
        )
        for lk in ix.links_by_h.get(hn, ()):
            st.update(ix.btids(lk))
            st.update(
                ls.source_table_id
                for ls in ix.sats_by_p.get(lk.link_name, ())
                if ls.source_table_id in bronze_tids
            )
        if len(st) > max_tables:
            ix.hfi.add(hn)
    return ix


def plan_feeders(
    ix: IrIndex, hfi: Sequence[str], max_tables: int
) -> tuple[list[PlanEntry], set[str]]:
    """Split each high-fan-in Hub star into <=max_tables Hub+Sat Z1->Z2 feeder batches."""
    out, covered = list[PlanEntry](), set[str]()
    for hn in hfi:
        ht, hs = ix.btids(ix.hubs[hn]), ix.sats_by_p.get(hn, [])
        st = sorted({s.source_table_id for s in hs if s.source_table_id in ix.bronze_tids})
        pin = [ht[0]] if (ht and any(t not in set(ht) for t in st)) else []
        rest = [t for t in sorted(set(st) | set(ht)) if t not in pin]
        for idx, ch in enumerate(chunks(rest, max_tables - len(pin)) or ([[]] if pin else []), 1):
            tset = set(pin) | set(ch)
            out.append((
                f"feeder_{hn}_{idx:03d}", "hub_sat_feeder",
                EntSet(
                    hubs={hn},
                    sats={s.sat_name for s in hs if s.source_table_id in tset},
                    tables=tset,
                ),
                (hn,),
            ))
            covered |= tset
    return out, covered


def plan_std_and_links(ix: IrIndex, max_tables: int) -> tuple[list[PlanEntry], set[str], set[str]]:
    """Group standard <=max_tables Hub stars and remaining multi-hub Links."""
    std_hubs = sorted(h for h in ix.hubs if h not in ix.hfi)
    adj: dict[str, set[str]] = {h: set() for h in std_hubs}
    for lk in ix.links.values():
        pnames = [p.hub_name for p in lk.participants if p.hub_name in adj]
        if len(pnames) == len(lk.participants) and len(pnames) >= 2:
            for i, a in enumerate(pnames):
                for b in pnames[i + 1 :]:
                    adj[a].add(b)
                    adj[b].add(a)

    seen_h, covered_t, covered_l, covered_z3 = set[str](), set[str](), set[str](), set[str]()
    std_entries: list[PlanEntry] = []

    def _fill_hub(ent: EntSet, hn: str) -> None:
        ent.tables.update(ix.btids(ix.hubs[hn]))
        for s in ix.sats_by_p.get(hn, ()):
            ent.sats.add(s.sat_name)
            if s.source_table_id in ix.bronze_tids:
                ent.tables.add(s.source_table_id)

    for root in std_hubs:
        if root in seen_h:
            continue
        comp, stack = set[str](), [root]
        while stack:
            if (cur := stack.pop()) not in seen_h:
                seen_h.add(cur)
                comp.add(cur)
                stack.extend(sorted(adj.get(cur, set()) - seen_h))
        ent = EntSet(hubs=set(comp))
        for hn in comp:
            _fill_hub(ent, hn)
        for lk in ix.links.values():
            if (ps := {p.hub_name for p in lk.participants}) and ps <= comp:
                ent.links.add(lk.link_name)
                ent.tables.update(ix.btids(lk))
                for ls in ix.sats_by_p.get(lk.link_name, ()):
                    ent.sats.add(ls.sat_name)
                    if ls.source_table_id in ix.bronze_tids:
                        ent.tables.add(ls.source_table_id)
        if len(ent.tables) <= max_tables:
            for nm in (*ix.pits, *ix.bvs, *ix.marts):
                sub = z3_closure(nm, ix, max_tables)
                if (
                    sub.hubs <= comp
                    and sub.links <= ent.links
                    and sub.sats <= ent.sats
                    and len(ent.tables | sub.tables) <= max_tables
                ):
                    ent.merge(sub)
                    covered_z3.add(nm)
            covered_l |= ent.links
            covered_t |= ent.tables
            std_entries.append((f"star_{root}", "hub_star", ent, tuple(sorted(comp))))
        else:
            for hn in sorted(comp):
                hent = EntSet(hubs={hn})
                _fill_hub(hent, hn)
                if len(hent.tables) <= max_tables:
                    covered_t |= hent.tables
                    std_entries.append((f"star_{hn}", "hub_star", hent, (hn,)))

    out = pack_entries(std_entries, max_tables)
    lnk_entries: list[PlanEntry] = []
    for lk in sorted(ix.links.values(), key=lambda x: x.link_name):
        if lk.link_name in covered_l:
            continue
        phubs = {p.hub_name for p in lk.participants if p.hub_name in ix.hubs}
        lt = ix.btids(lk)
        lsats = ix.sats_by_p.get(lk.link_name, [])
        pins = sorted({
            ht[0]
            for hn in phubs
            if (ht := ix.btids(ix.hubs[hn])) and not (set(ht) & set(lt))
        })
        all_lt = sorted(
            set(lt) | {s.source_table_id for s in lsats if s.source_table_id in ix.bronze_tids}
        )
        cap = max(1, max_tables - min(len(pins), max_tables - 1))
        for idx, ch in enumerate(chunks(all_lt, cap) or ([[]] if pins else []), 1):
            tset = set(ch) | set(pins[: max(0, max_tables - len(ch))])
            lnk_entries.append((
                f"lnk_{lk.link_name}_{idx:03d}", "hub_star",
                EntSet(
                    hubs=phubs,
                    links={lk.link_name},
                    sats={s.sat_name for s in lsats if s.source_table_id in tset},
                    tables=tset,
                ),
                tuple(sorted(phubs)),
            ))
            covered_t |= tset
    out.extend(pack_entries(lnk_entries, max_tables))
    return out, covered_t, covered_z3


def entity_dumps(ir: CertifiedVaultIR) -> dict[str, dict[str, Any]]:
    """Serialize IR entities and tables by key for delta unchanged-CQ comparisons."""
    pairs = (
        ("b:", ir.bronze_tables, "source_table_id"), ("s:", ir.staging_views, "source_table_id"),
        ("", ir.hubs, "hub_name"), ("", ir.links, "link_name"), ("", ir.satellites, "sat_name"),
        ("", ir.pit_bridges, "object_name"), ("", ir.business_rule_sats, "sat_name"),
        ("", ir.information_marts, "view_name"),
    )
    return {
        f"{pfx}{getattr(x, attr)}": x.model_dump(mode="json")
        for pfx, seq, attr in pairs
        for x in seq
    }


def cq_entities(
    cq: CompetencyQuestionSpec, ont: GraphAOntology, ir: CertifiedVaultIR,
    resolver: CqResolverFn, ix: IrIndex, max_tables: int,
) -> EntSet:
    """Resolve the minimal Z0..Z4 entities and Bronze table IDs required by one CQ."""
    ahub, nodes, edges, c2h, _, _, sats, _, need, _ = resolver(cq, ont, ir)
    ent = EntSet(hubs={ahub.hub_name})
    ent.hubs.update(h.hub_name for u in nodes if (h := c2h.get(u)) is not None)
    ent.links.update(lk.link_name for _, _, _, lk in edges if lk is not None)
    pnames = ent.hubs | ent.links
    for s in sats:
        if s.parent_name in pnames and s.sat_name in ix.sats:
            cols = {a.name for a in s.attributes} | (
                {s.applied_dts_col} if s.applied_dts_col else set()
            )
            if not need or (need & cols) or s.sat_kind == "ESAT":
                ent.sats.add(s.sat_name)
    if cq.temporal_mode in ("AS_OF_PIT", "BITEMPORAL_AS_AT"):
        for pb in ix.pits.values():
            if pb.object_kind == "PIT" and pb.root_hub in ent.hubs:
                ent.pits.add(pb.object_name)
                ent.sats.update(t for t in pb.target_satellites_or_links if t in ix.sats)
    for bv in ix.bvs.values():
        if bv.parent_name in pnames and (need & {f.name for f in bv.computed_fields}):
            ent.merge(z3_closure(bv.sat_name, ix, max_tables))
    for m in ix.marts.values():
        if (
            m.view_kind == "CURRENT"
            and m.root_entity in ent.hubs
            and cq.temporal_mode in ("CURRENT", "INTERVAL_HISTORY")
        ):
            ent.merge(z3_closure(m.view_name, ix, max_tables))
        elif m.view_kind == "ESAT_INTERVALS" and (
            any(j in ent.links for j in m.joined_entities) or m.root_entity in ent.sats
        ):
            ent.marts.add(m.view_name)
    ent.tables.update(
        ix.sats[sn].source_table_id
        for sn in ent.sats
        if ix.sats[sn].source_table_id in ix.bronze_tids
    )
    for ln in ent.links:
        ent.tables.update(ix.btids(ix.links[ln]))
    for hn in ent.hubs:
        ht = ix.btids(ix.hubs[hn])
        if hn not in ix.hfi and len(ht) <= max_tables:
            ent.tables.update(ht)
        elif ht and not (set(ht) & ent.tables):
            ent.tables.add(ht[0])
    return ent


__all__ = [
    "MICRO_BATCH_TABLE_LIMIT",
    "BatchKind",
    "CqResolverFn",
    "EntSet",
    "IrIndex",
    "MicroBatch",
    "MicroBatchPlan",
    "PlanEntry",
    "build_index",
    "chunks",
    "cq_entities",
    "entity_dumps",
    "pack_entries",
    "plan_feeders",
    "plan_std_and_links",
    "slice_ir",
    "truncated_entities_for",
    "z3_closure",
]

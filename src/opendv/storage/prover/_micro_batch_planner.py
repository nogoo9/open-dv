"""Micro-batch planning, oversized PIT/Bridge pruning, and delta CQ classification (D16).

Strictly Layer 2a: imports only opendv.models, stdlib, and sibling _micro_batch_plan.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.diagnostics import CqProofStatus
from opendv.models.errors import OpenDVError
from opendv.models.ontology import GraphAOntology
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.prover._micro_batch_plan import (
    MICRO_BATCH_TABLE_LIMIT,
    CqResolverFn,
    EntSet,
    IrIndex,
    MicroBatch,
    MicroBatchPlan,
    PlanEntry,
    build_index,
    chunks,
    cq_entities,
    entity_dumps,
    pack_entries,
    plan_feeders,
    plan_std_and_links,
    slice_ir,
    truncated_entities_for,
    z3_closure,
)

MAX_PRUNED_PIT_TARGETS = 16


def _cq_spec_sig(cq: CompetencyQuestionSpec) -> dict[str, Any]:
    return cq.model_dump(
        mode="json",
        include={
            "anchor_concept_uri",
            "required_concept_uris",
            "required_relationship_uris",
            "required_attributes",
            "aggregation_grain_uris",
            "temporal_mode",
            "as_of_timestamp",
            "filter_predicates",
        },
    )


def _prune_pit_bridge(
    nm: str, ix: IrIndex, max_tables: int, pref_ents: set[str]
) -> EntSet | None:
    """Prune an oversized PIT/Bridge closure to <=max_tables prioritizing active-CQ targets."""
    pb = ix.pits[nm]
    pruned = EntSet(pits={nm})
    if pb.root_hub in ix.hubs:
        pruned.hubs.add(pb.root_hub)
        if ht := ix.btids(ix.hubs[pb.root_hub]):
            pruned.tables.add(ht[0])
    if len(pruned.tables) > max_tables:
        return None
    raw_tgts = list(
        dict.fromkeys([
            *((pb.recursive_hal_link,) if pb.recursive_hal_link else ()),
            *pb.target_satellites_or_links,
            *(h.link_name for h in pb.hops),
        ])
    )
    order_idx = {t: i for i, t in enumerate(raw_tgts)}
    if pb.object_kind == "BRIDGE":
        # Preserve hop-chain ordering on Bridges so prefix hops stay connected.
        ordered = sorted(raw_tgts, key=lambda t: (t != pb.recursive_hal_link, order_idx[t]))
    else:
        ordered = sorted(raw_tgts, key=lambda t: (t not in pref_ents, order_idx[t]))
    added = 0
    for tgt in ordered:
        # Cap pruned targets to avoid O(K^2) snap_union OOM in Z3 PIT DML on DuckDB 1GB.
        if pb.object_kind == "PIT" and added >= MAX_PRUNED_PIT_TARGETS:
            break
        if tgt not in ix.sats and tgt not in ix.links:
            continue
        dep = z3_closure(tgt, ix, max_tables)
        if len(pruned.tables | dep.tables) <= max_tables:
            pruned.merge(dep)
            added += 1
    return pruned if (added > 0 and pruned.tables) else None


def plan_micro_batches(
    ir: CertifiedVaultIR,
    *,
    max_tables: int = MICRO_BATCH_TABLE_LIMIT,
    ontology: GraphAOntology | None = None,
    carried_forward_cq_ids: Collection[str] = (),
    prior_ir: CertifiedVaultIR | None = None,
    prior_ontology: GraphAOntology | None = None,
    prior_cq_statuses: Mapping[str, CqProofStatus] | None = None,
    cq_resolver: CqResolverFn | None = None,
) -> MicroBatchPlan:
    """Slice CertifiedVaultIR into <=max_tables micro-batches before SQL compile/AST checks."""
    if max_tables < 2:
        raise ValueError(f"max_tables must be >= 2 (got {max_tables})")
    bronze_tids = {b.source_table_id for b in ir.bronze_tables}
    cqs = tuple(ontology.competency_questions) if ontology is not None else ()
    cf_exp = set(carried_forward_cq_ids)
    if len(bronze_tids) <= max_tables:
        return MicroBatchPlan(
            batches=(
                MicroBatch(
                    "full",
                    "full",
                    ir,
                    tuple(sorted(bronze_tids)),
                    tuple(sorted(h.hub_name for h in ir.hubs)),
                    tuple(q.cq_id for q in cqs if q.cq_id not in cf_exp),
                ),
            ),
            is_sliced=False,
            high_fan_in_hubs=(),
            carried_forward_cq_ids=tuple(q.cq_id for q in cqs if q.cq_id in cf_exp),
        )

    ix = build_index(ir, bronze_tids, max_tables)
    hfi = tuple(sorted(ix.hfi))
    raw, covered_t = plan_feeders(ix, hfi, max_tables)
    std_raw, std_cov_t, covered_z3 = plan_std_and_links(ix, max_tables)
    raw.extend(std_raw)
    covered_t |= std_cov_t

    cq_ents_by_id: dict[str, EntSet] = {}
    invalid_set: set[str] = set()
    pref_ents: set[str] = set()
    if ontology is not None and cq_resolver is not None:
        for cq in cqs:
            if cq.cq_id in cf_exp:
                continue
            try:
                ce = cq_entities(cq, ontology, ir, cq_resolver, ix, max_tables)
            except (OpenDVError, ValueError, TypeError):
                invalid_set.add(cq.cq_id)
                continue
            cq_ents_by_id[cq.cq_id] = ce
            pref_ents |= ce.names()

    z3_entries: list[PlanEntry] = []
    deferred_z3: list[str] = []
    for nm in sorted((*ix.pits, *ix.bvs, *ix.marts)):
        if nm in covered_z3:
            continue
        sub = z3_closure(nm, ix, max_tables)
        if sub.tables and len(sub.tables) <= max_tables:
            covered_t |= sub.tables
            z3_entries.append((f"z3_z4_{nm}", "z3_z4_closure", sub, tuple(sorted(sub.hubs))))
        else:
            deferred_z3.append(nm)
            if nm in ix.pits and sub.tables:
                pruned = _prune_pit_bridge(nm, ix, max_tables, pref_ents)
                if pruned is not None:
                    covered_t |= pruned.tables
                    z3_entries.append(
                        (f"z3_z4_{nm}", "z3_z4_closure", pruned, tuple(sorted(pruned.hubs)))
                    )
    raw.extend(pack_entries(z3_entries, max_tables))
    for idx, ch in enumerate(chunks(sorted(bronze_tids - covered_t), max_tables), 1):
        raw.append((f"standalone_{idx:03d}", "standalone", EntSet(tables=set(ch)), ()))

    batch_cqs: dict[int, list[str]] = {}
    cf_ids, deferred_ids, invalid_ids = list[str](), list[str](), list[str]()
    prior_cq_map = (
        {q.cq_id: q for q in prior_ontology.competency_questions}
        if prior_ontology is not None
        else None
    )
    cur_d: dict[str, dict[str, Any]] | None = None
    prev_d: dict[str, dict[str, Any]] | None = None
    for cq in cqs:
        if cq.cq_id in cf_exp:
            cf_ids.append(cq.cq_id)
            continue
        if ontology is None or cq_resolver is None:
            deferred_ids.append(cq.cq_id)
            continue
        if cq.cq_id in invalid_set:
            invalid_ids.append(cq.cq_id)
            continue
        ce = cq_ents_by_id[cq.cq_id]
        hit = next((i for i, (_, _, be, _) in enumerate(raw) if be.contains(ce)), None)
        if len(ce.tables) <= max_tables and hit is not None:
            batch_cqs.setdefault(hit, []).append(cq.cq_id)
            continue
        can_cf = (
            len(ce.tables) <= max_tables
            and prior_ir is not None
            and prior_cq_statuses is not None
            and prior_cq_statuses.get(cq.cq_id) in ("PASSED", "CARRIED_FORWARD_CLEAN")
            and prior_cq_map is not None
            and cq.cq_id in prior_cq_map
            and _cq_spec_sig(cq) == _cq_spec_sig(prior_cq_map[cq.cq_id])
        )
        if can_cf and prior_ir is not None:
            if cur_d is None or prev_d is None:
                cur_d, prev_d = entity_dumps(ir), entity_dumps(prior_ir)
            keys = ce.names() | {f"b:{t}" for t in ce.tables} | {
                f"s:{t}" for t in ce.tables if (f"s:{t}" in cur_d or f"s:{t}" in prev_d)
            }
            if keys and all(k in cur_d and k in prev_d and cur_d[k] == prev_d[k] for k in keys):
                cf_ids.append(cq.cq_id)
                continue
        deferred_ids.append(cq.cq_id)

    return MicroBatchPlan(
        batches=tuple(
            MicroBatch(
                bid,
                kind,
                slice_ir(ir, ent),
                tuple(sorted(ent.tables)),
                anc,
                tuple(batch_cqs.get(i, ())),
                truncated_entities_for(ir, ent, bronze_tids),
            )
            for i, (bid, kind, ent, anc) in enumerate(raw)
        ),
        is_sliced=True,
        high_fan_in_hubs=hfi,
        carried_forward_cq_ids=tuple(cf_ids),
        deferred_cq_ids=tuple(deferred_ids),
        invalid_cq_ids=tuple(invalid_ids),
        deferred_z3_objects=tuple(deferred_z3),
    )


__all__ = ["plan_micro_batches"]

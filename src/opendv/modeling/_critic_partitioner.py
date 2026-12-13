"""Deterministic >80-entity 1-hop cluster partitioning and verdict aggregation for Gate V7."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from opendv.modeling._interrupt_policy import select_decisions_for_ir
from opendv.modeling._mmad_critics import (
    apply_mmad_rubric_gate,
    merge_cluster_verdicts_core,
    parse_critic_verdict,
)
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    ModelingTurnResult,
)
from opendv.modeling.prompts import build_v7_prompt, scan_fragility_surface
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import FragilitySurfaceSummary, ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget, ModelTier
from opendv.models.project import HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedVaultIR,
)
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.verifier.ports import VerifierReport

CLUSTER_REVIEW_ENTITY_TRIGGER: Final[int] = 80
MAX_CLUSTER_OWNED_ENTITIES: Final[int] = 75


@dataclass(frozen=True)
class CriticClusterPartition:
    """Disjoint core-entity partition with read-only 1-hop boundary Hubs for Gate V7."""

    cluster_id: str
    owned_entity_names: frozenset[str]
    boundary_hub_names: frozenset[str]
    scoped_ir: CertifiedVaultIR
    has_priority_signals: bool = False


def total_core_entities(ir: CertifiedVaultIR) -> int:
    """Return total count of core Data Vault entities (Hubs + Links + Satellites)."""
    return len(ir.hubs) + len(ir.links) + len(ir.satellites)


def _core_names(ir: CertifiedVaultIR) -> set[str]:
    return {
        *(h.hub_name for h in ir.hubs),
        *(k.link_name for k in ir.links),
        *(s.sat_name for s in ir.satellites),
    }


def _priority_names(ir: CertifiedVaultIR, report: VerifierReport | None) -> set[str]:
    targets = {j.entity_name for j in ir.justifications if j.entity_name}
    if report is not None:
        targets.update(
            d.entity_name
            for d in (*report.v1_v6_diagnostics, *report.v6b_diagnostics, *report.all_diagnostics)
            if d.entity_name
        )
    return targets


def _ref_tids(ir: CertifiedVaultIR) -> set[str]:
    tids = {
        *(sb.table_id for h in ir.hubs for sb in h.source_bindings if sb.table_id),
        *(bk.table_id for h in ir.hubs for bk in h.business_keys if bk.table_id),
        *(sb.table_id for k in ir.links for sb in k.source_bindings if sb.table_id),
        *(sb.table_id for s in ir.satellites for sb in s.source_bindings if sb.table_id),
    }
    tids.update(s.source_table_id for s in ir.satellites if s.source_table_id)
    tids.update(bt.source_table_id for bt in ir.bronze_tables if bt.source_table_id)
    tids.update(sv.source_table_id for sv in ir.staging_views if sv.source_table_id)
    return tids


def _pack_star_chunks(stars: list[list[str]], max_e: int) -> list[list[str]]:
    chunks: list[list[str]] = []
    cur: list[str] = []
    for star in stars:
        if not star:
            continue
        if len(star) <= max_e:
            if cur and len(cur) + len(star) > max_e:
                chunks.append(cur)
                cur = list(star)
            else:
                cur.extend(star)
        else:
            if cur:
                chunks.append(cur)
                cur = []
            chunks.extend(star[i : i + max_e] for i in range(0, len(star), max_e))
    if cur:
        chunks.append(cur)
    return chunks


def _boundary_hubs_for_owned(
    ir: CertifiedVaultIR,
    owned: frozenset[str],
    hubs: dict[str, CertifiedHubSpec],
    links: dict[str, CertifiedLinkSpec],
) -> frozenset[str]:
    bh: set[str] = set()
    for k in ir.links:
        if k.link_name in owned:
            bh.update(
                p.hub_name
                for p in k.participants
                if p.hub_name in hubs and p.hub_name not in owned
            )
            if k.driving_hub and k.driving_hub in hubs and k.driving_hub not in owned:
                bh.add(k.driving_hub)
    for s in ir.satellites:
        if s.sat_name not in owned:
            continue
        if s.parent_name in hubs and s.parent_name not in owned:
            bh.add(s.parent_name)
        elif s.parent_name in links:
            bh.update(
                p.hub_name
                for p in links[s.parent_name].participants
                if p.hub_name in hubs and p.hub_name not in owned
            )
    return frozenset(bh)


def partition_vault_for_critic(
    ir: CertifiedVaultIR,
    *,
    report: VerifierReport | None = None,
    max_entities: int = MAX_CLUSTER_OWNED_ENTITIES,
    trigger_count: int = CLUSTER_REVIEW_ENTITY_TRIGGER,
) -> list[CriticClusterPartition]:
    """Partition CertifiedVaultIR into disjoint <=max_entities 1-hop neighborhoods."""
    all_core = _core_names(ir)
    prio = _priority_names(ir, report)
    if total_core_entities(ir) <= trigger_count:
        return [
            CriticClusterPartition(
                cluster_id="cluster_001",
                owned_entity_names=frozenset(all_core),
                boundary_hub_names=frozenset(),
                scoped_ir=ir,
                has_priority_signals=bool((all_core & prio) or ir.justifications),
            )
        ]

    hub_map = {h.hub_name: h for h in ir.hubs}
    link_map = {k.link_name: k for k in ir.links}
    links_by_hub: dict[str | None, list[str]] = defaultdict(list)
    for k in ir.links:
        anc = (
            k.driving_hub
            if k.driving_hub in hub_map
            else next((p.hub_name for p in k.participants if p.hub_name in hub_map), None)
        )
        links_by_hub[anc].append(k.link_name)

    sats_by_hub: dict[str | None, list[str]] = defaultdict(list)
    sats_by_lnk: dict[str, list[str]] = defaultdict(list)
    for s in ir.satellites:
        if s.parent_name in hub_map:
            sats_by_hub[s.parent_name].append(s.sat_name)
        elif s.parent_name in link_map:
            sats_by_lnk[s.parent_name].append(s.sat_name)
        else:
            sats_by_hub[None].append(s.sat_name)

    stars: list[list[str]] = []
    for h in ir.hubs:
        st = [h.hub_name, *sats_by_hub[h.hub_name]]
        for ln in links_by_hub[h.hub_name]:
            st.extend((ln, *sats_by_lnk[ln]))
        stars.append(st)
    if orphan := [
        *sats_by_hub[None],
        *(x for ln in links_by_hub[None] for x in (ln, *sats_by_lnk[ln])),
    ]:
        stars.append(orphan)

    out: list[CriticClusterPartition] = []
    for idx, owned_l in enumerate(_pack_star_chunks(stars, max(1, max_entities)), start=1):
        owned = frozenset(owned_l)
        bh = _boundary_hubs_for_owned(ir, owned, hub_map, link_map)
        justs = [
            j
            for j in ir.justifications
            if j.entity_name in owned or (idx == 1 and j.entity_name not in all_core)
        ]
        tmp = ir.model_copy(
            update={
                "hubs": [h for h in ir.hubs if h.hub_name in owned or h.hub_name in bh],
                "links": [k for k in ir.links if k.link_name in owned],
                "satellites": [s for s in ir.satellites if s.sat_name in owned],
                "justifications": justs,
            }
        )
        tids = _ref_tids(tmp)
        scoped = tmp.model_copy(
            update={
                "bronze_tables": [bt for bt in ir.bronze_tables if bt.source_table_id in tids],
                "staging_views": [sv for sv in ir.staging_views if sv.source_table_id in tids],
                "pit_bridges": [
                    pb
                    for pb in ir.pit_bridges
                    if pb.root_hub in owned
                    or any(t in owned for t in pb.target_satellites_or_links)
                ],
                "information_marts": [
                    mv
                    for mv in ir.information_marts
                    if mv.root_entity in owned or any(je in owned for je in mv.joined_entities)
                ],
                "column_triage": [
                    ct
                    for ct in ir.column_triage
                    if ct.table_id in tids or ct.target_ref in owned
                ],
            }
        )
        out.append(
            CriticClusterPartition(
                cluster_id=f"cluster_{idx:03d}",
                owned_entity_names=owned,
                boundary_hub_names=bh,
                scoped_ir=scoped,
                has_priority_signals=bool(owned & prio) or bool(justs),
            )
        )
    return out


def scope_report_for_partition(
    report: VerifierReport,
    partition: CriticClusterPartition,
) -> VerifierReport:
    """Scope VerifierReport diagnostics and remediation hints to entities owned by partition."""
    names = set(partition.owned_entity_names) | {
        j.entity_name for j in partition.scoped_ir.justifications if j.entity_name
    }
    v1_v6 = [d for d in report.v1_v6_diagnostics if d.entity_name in names]
    v6b = [d for d in report.v6b_diagnostics if d.entity_name in names]
    v1_fails = sum(1 for d in v1_v6 if d.severity != "ADVISORY")
    v6b_fails = sum(1 for d in v6b if d.severity != "ADVISORY")
    return report.model_copy(
        update={
            "v1_v6_diagnostics": v1_v6,
            "v6b_diagnostics": v6b,
            "all_diagnostics": [d for d in report.all_diagnostics if d.entity_name in names],
            "remediation_hints": [h for h in report.remediation_hints if h.entity_name in names],
            "v1_v6_fail_count": v1_fails,
            "v6b_fail_count": v6b_fails,
            "passed": v1_fails == 0 and v6b_fails == 0,
        }
    )


def scope_profiles_for_partition(
    profiles: Sequence[SourceProfile],
    partition: CriticClusterPartition,
) -> list[SourceProfile]:
    """Scope SourceProfile tables to those referenced by partition.scoped_ir."""
    tids = _ref_tids(partition.scoped_ir)
    if not tids:
        return []
    out: list[SourceProfile] = []
    for prof in profiles:
        if not (tables := [t for t in prof.tables if t.table_id in tids]):
            continue
        ovs = [
            o for o in prof.pk_containment_overlaps
            if o.left_table_id in tids or o.right_table_id in tids
        ]
        out.append(
            prof.model_copy(
                update={
                    "tables": tables,
                    "table_count": len(tables),
                    "pk_containment_overlaps": ovs,
                }
            )
        )
    return out


def aggregate_cluster_verdicts(
    ir: CertifiedVaultIR,
    partitions: Sequence[CriticClusterPartition],
    audited: Sequence[tuple[CriticClusterPartition, SemanticCriticVerdict]],
    *,
    policy: CegarPolicy = "balanced",
    cross_provider_paired: bool = False,
) -> SemanticCriticVerdict:
    """Aggregate per-cluster V7 verdicts into a single M-MAD-gated SemanticCriticVerdict."""
    all_core = _core_names(ir)
    aud_owned = {e for part, _ in audited for e in (part.owned_entity_names & all_core)}
    items = [([j.waiver_id for j in p.scoped_ir.justifications], v) for p, v in audited]
    return merge_cluster_verdicts_core(
        all_core=all_core,
        audited_owned=aud_owned,
        total_partitions=len(partitions),
        items=items,
        known_ir_wids={j.waiver_id for j in ir.justifications},
        policy=policy,
        cross_provider_paired=cross_provider_paired,
    )


@dataclass(frozen=True)
class V7ExecSpec:
    """Bundled configuration for single- and multi-cluster Gate V7 execution."""

    run_id: str
    ontology: GraphAOntology | None
    policy: CegarPolicy
    budget: HarnessBudget
    harness: ModelingHarnessPort
    paired: bool
    tier: ModelTier
    override: str | None
    sys_inst: str
    guide: str
    ovr: Mapping[str, str]
    prefs: ModelingPreferences
    hints: str | None
    loader: ModelingPackLoader | None
    frag: FragilitySurfaceSummary | None
    assumptions: Sequence[HorizonAssumptionSpec]
    prior_v8: HorizonCriticVerdict | None
    sink: ModelingEventSink | None
    decs: Sequence[ProjectModelingDecision]
    dedup_keys: Sequence[str]
    telemetry: dict[str, Any] | None
    turns_offset: int
    tokens_offset: int


async def execute_v7_critic(
    ir: CertifiedVaultIR,
    report: VerifierReport,
    profiles: Sequence[SourceProfile],
    cfg: V7ExecSpec,
) -> tuple[SemanticCriticVerdict, ModelingTurnResult]:
    """Execute single- or multi-cluster Gate V7 audit within remaining HarnessBudget."""

    async def _one(
        t_ir: CertifiedVaultIR,
        t_rep: VerifierReport,
        t_profs: Sequence[SourceProfile],
        t_bgt: HarnessBudget,
        cid: str | None,
        bh: set[str] | None,
    ) -> tuple[SemanticCriticVerdict, ModelingTurnResult]:
        frag = (
            cfg.frag
            if cid is None and cfg.frag is not None
            else scan_fragility_surface(t_ir, t_profs)
        )
        sel, _, drop = select_decisions_for_ir(cfg.decs, t_ir, cfg.ontology, t_profs)
        if cfg.telemetry is not None and drop > 0:
            cfg.telemetry["decision_overflow_dropped"] = max(
                int(cfg.telemetry.get("decision_overflow_dropped", 0)), drop
            )
        prompt = build_v7_prompt(
            t_ir, t_rep, t_profs, cfg.ontology, modeling_preferences=cfg.prefs,
            business_context_hints=cfg.hints, guide_markdown=cfg.guide, pack_loader=cfg.loader,
            horizon_assumptions=cfg.assumptions, prior_v8_verdict=cfg.prior_v8,
            active_modeling_decisions=sel, answered_dedup_keys=cfg.dedup_keys,
            cluster_id=cid, boundary_hubs=bh,
        )
        meta: dict[str, Any] = {
            "model_overrides": dict(cfg.ovr),
            "table_count": sum(len(p.tables) for p in t_profs),
            "fragility_surface": frag.model_dump(mode="json"),
        }
        if cid is not None:
            meta["cluster_id"], meta["boundary_hubs"] = cid, sorted(bh or ())
        req = ModelingTurnRequest(
            run_id=cfg.run_id, agent_id="dv-semantic-critic", step="step6", prompt=prompt,
            system_instructions=cfg.sys_inst, output_schema=SemanticCriticVerdict,
            model_tier=cfg.tier, model_override=cfg.override, cegar_policy=cfg.policy,
            role_kind="none", allowed_tools=[], budget=t_bgt, cluster_id=cid, metadata=meta,
        )
        res = await cfg.harness.run_turn(req, event_sink=cfg.sink)
        v = parse_critic_verdict(
            res, SemanticCriticVerdict, agent_id="dv-semantic-critic", run_id=cfg.run_id
        )
        if v.interrupt_questions:
            qs = [
                q.model_copy(update={"source_agent": "dv-semantic-critic"})
                if q.source_agent == "ship-vault" else q
                for q in v.interrupt_questions[:3]
            ]
            v = v.model_copy(update={"interrupt_questions": qs})
        return v, res

    parts = partition_vault_for_critic(ir, report=report)
    if len(parts) == 1:
        v, res = await _one(ir, report, profiles, cfg.budget, None, None)
        return apply_mmad_rubric_gate(
            v.model_copy(update={"cross_provider_paired": cfg.paired}), policy=cfg.policy
        ), res

    ordered = sorted(parts, key=lambda p: (0 if p.has_priority_signals else 1))
    audited: list[tuple[CriticClusterPartition, SemanticCriticVerdict]] = []
    t_sum = tok_sum = in_tok = out_tok = 0
    rep_any = False
    last_res: ModelingTurnResult | None = None
    for part in ordered:
        if audited and (
            cfg.turns_offset + t_sum >= cfg.budget.max_turns
            or cfg.tokens_offset + tok_sum >= cfg.budget.max_tokens
        ):
            break
        pb = cfg.budget.model_copy(
            update={
                "max_turns": max(1, cfg.budget.max_turns - (cfg.turns_offset + t_sum)),
                "max_tokens": max(1, cfg.budget.max_tokens - (cfg.tokens_offset + tok_sum)),
            }
        )
        cv, res = await _one(
            part.scoped_ir,
            scope_report_for_partition(report, part),
            scope_profiles_for_partition(profiles, part),
            pb,
            part.cluster_id,
            set(part.boundary_hub_names),
        )
        audited.append((part, cv))
        t_sum += res.turns_used
        tok_sum += res.total_tokens
        in_tok += res.input_tokens
        out_tok += res.output_tokens
        rep_any = rep_any or (res.token_count_source == "reported")
        last_res = res

    agg = aggregate_cluster_verdicts(
        ir, ordered, audited, policy=cfg.policy, cross_provider_paired=cfg.paired
    )
    assert last_res is not None
    return agg, last_res.model_copy(
        update={
            "structured_output": agg,
            "turns_used": t_sum,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tok_sum,
            "token_count_source": "reported" if rep_any else "estimated",
        }
    )


__all__ = [
    "CLUSTER_REVIEW_ENTITY_TRIGGER",
    "MAX_CLUSTER_OWNED_ENTITIES",
    "CriticClusterPartition",
    "V7ExecSpec",
    "aggregate_cluster_verdicts",
    "execute_v7_critic",
    "partition_vault_for_critic",
    "scope_profiles_for_partition",
    "scope_report_for_partition",
    "total_core_entities",
]

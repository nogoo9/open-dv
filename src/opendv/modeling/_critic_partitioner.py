"""Deterministic >80-entity 1-hop cluster partitioning and verdict aggregation for Gate V7."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from opendv.modeling._interrupt_policy import select_decisions_for_ir_with_dropped
from opendv.modeling._mmad_critics import (
    apply_mmad_rubric_gate,
    merge_cluster_verdicts_core,
    parse_critic_verdict,
)
from opendv.modeling._v8_partitioner import (
    build_scoped_partition_ir,
    count_fragility_stars,
    has_fragility_signals,
    ref_tids_for_ir,
    scope_profiles_for_ir,
)
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    ModelingTurnResult,
)
from opendv.modeling.prompts import build_v7_prompt, scan_fragility_surface
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import FragilitySurfaceSummary, ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget, ModelTier
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec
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
    """Disjoint core-entity partition with read-only 1-hop boundary Hubs for Gate V7/V8."""

    cluster_id: str
    owned_entity_names: frozenset[str]
    boundary_hub_names: frozenset[str]
    scoped_ir: CertifiedVaultIR
    has_priority_signals: bool = False
    audited_fragility_stars: int = 0
    total_fragility_stars: int = 0
    compaction_applied: bool = False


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
    return ref_tids_for_ir(ir)


def _pack_star_chunks_with_stars(
    stars: list[list[str]], max_e: int
) -> list[tuple[list[str], list[list[str]]]]:
    chunks: list[tuple[list[str], list[list[str]]]] = []
    cur: list[str] = []
    cur_stars: list[list[str]] = []
    for star in stars:
        if not star:
            continue
        if len(star) <= max_e:
            if cur and len(cur) + len(star) > max_e:
                chunks.append((cur, cur_stars))
                cur = list(star)
                cur_stars = [star]
            else:
                cur.extend(star)
                cur_stars.append(star)
        else:
            if cur:
                chunks.append((cur, cur_stars))
                cur, cur_stars = [], []
            for i in range(0, len(star), max_e):
                chunks.append((star[i : i + max_e], [star[i : i + max_e]]))
    if cur:
        chunks.append((cur, cur_stars))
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
    v8_fragility_filter: bool = False,
    profiles: Sequence[SourceProfile] = (),
    locks: EvolutionLockSpec | None = None,
    ontology: GraphAOntology | None = None,
) -> list[CriticClusterPartition]:
    """Partition CertifiedVaultIR into disjoint <=max_entities 1-hop + transitive Z3/Z4 closures."""
    all_core = _core_names(ir)
    prio = _priority_names(ir, report)
    total_entities = total_core_entities(ir)
    compaction = total_entities > MAX_CLUSTER_OWNED_ENTITIES

    hub_map = {h.hub_name: h for h in ir.hubs}
    link_map = {k.link_name: k for k in ir.links}
    sat_map = {s.sat_name: s for s in ir.satellites}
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

    if total_entities <= trigger_count:
        frag_stars = 0
        if v8_fragility_filter:
            frag = scan_fragility_surface(ir, profiles, locks, ontology)
            if not has_fragility_signals(frag):
                return []
            frag_stars = count_fragility_stars(frag, stars, ir)
        return [
            CriticClusterPartition(
                cluster_id="cluster_001",
                owned_entity_names=frozenset(all_core),
                boundary_hub_names=frozenset(),
                scoped_ir=ir,
                has_priority_signals=bool((all_core & prio) or ir.justifications),
                audited_fragility_stars=frag_stars,
                total_fragility_stars=frag_stars,
                compaction_applied=compaction,
            )
        ]

    out: list[CriticClusterPartition] = []
    for idx, (owned_l, chunk_stars) in enumerate(
        _pack_star_chunks_with_stars(stars, max(1, max_entities)), start=1
    ):
        owned = frozenset(owned_l)
        init_bh = _boundary_hubs_for_owned(ir, owned, hub_map, link_map)
        justs = [
            j
            for j in ir.justifications
            if j.entity_name in owned or (idx == 1 and j.entity_name not in all_core)
        ]
        scoped, bh = build_scoped_partition_ir(
            ir,
            owned=owned,
            initial_bh=init_bh,
            justs=justs,
            hub_map=hub_map,
            link_map=link_map,
            sat_map=sat_map,
        )
        frag_stars = 0
        if v8_fragility_filter:
            p_profs = scope_profiles_for_ir(profiles, scoped)
            frag = scan_fragility_surface(scoped, p_profs, locks, ontology)
            if not has_fragility_signals(frag):
                continue
            frag_stars = count_fragility_stars(frag, chunk_stars, scoped)
        out.append(
            CriticClusterPartition(
                cluster_id=f"cluster_{idx:03d}",
                owned_entity_names=owned,
                boundary_hub_names=bh,
                scoped_ir=scoped,
                has_priority_signals=bool(owned & prio) or bool(justs),
                audited_fragility_stars=frag_stars,
                total_fragility_stars=frag_stars,
                compaction_applied=compaction,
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
    return scope_profiles_for_ir(profiles, partition.scoped_ir)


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
        sel, _, drop, drop_ids = select_decisions_for_ir_with_dropped(
            cfg.decs, t_ir, cfg.ontology, t_profs
        )
        if cfg.telemetry is not None:
            if drop > 0:
                cfg.telemetry["decision_overflow_dropped"] = max(
                    int(cfg.telemetry.get("decision_overflow_dropped", 0)), drop
                )
            if drop_ids:
                existing = list(cfg.telemetry.get("dropped_decision_ids", ()))
                cfg.telemetry["dropped_decision_ids"] = list(
                    dict.fromkeys([*existing, *drop_ids])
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
    prio_parts = [p for p in ordered if p.has_priority_signals]
    rest_parts = [p for p in ordered if not p.has_priority_signals]
    audited: list[tuple[CriticClusterPartition, SemanticCriticVerdict]] = []
    t_sum = tok_sum = in_tok = out_tok = 0
    rep_any = False
    last_res: ModelingTurnResult | None = None

    async def _run_wave(wave: Sequence[CriticClusterPartition]) -> None:
        nonlocal t_sum, tok_sum, in_tok, out_tok, rep_any, last_res
        if not wave:
            return
        pb = cfg.budget.model_copy(
            update={
                "max_turns": max(1, cfg.budget.max_turns - (cfg.turns_offset + t_sum)),
                "max_tokens": max(1, cfg.budget.max_tokens - (cfg.tokens_offset + tok_sum)),
            }
        )
        results = await asyncio.gather(
            *(
                _one(
                    part.scoped_ir,
                    scope_report_for_partition(report, part),
                    scope_profiles_for_partition(profiles, part),
                    pb,
                    part.cluster_id,
                    set(part.boundary_hub_names),
                )
                for part in wave
            ),
            return_exceptions=True,
        )
        for part, item in zip(wave, results, strict=True):
            if isinstance(item, OpenDVError):
                raise item
            if isinstance(item, Exception):
                raise OpenDVError(
                    f"Gate V7 partition '{part.cluster_id}' failed: {type(item).__name__}: {item}",
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    run_id=cfg.run_id,
                ) from item
            if isinstance(item, BaseException):
                raise item
            cv, res = item
            audited.append((part, cv))
            t_sum += res.turns_used
            tok_sum += res.total_tokens
            in_tok += res.input_tokens
            out_tok += res.output_tokens
            rep_any = rep_any or (res.token_count_source == "reported")
            last_res = res

    rem_turns_1 = max(1, cfg.budget.max_turns - cfg.turns_offset)
    await _run_wave(prio_parts[:rem_turns_1])
    if not (
        audited
        and (
            cfg.turns_offset + t_sum >= cfg.budget.max_turns
            or cfg.tokens_offset + tok_sum >= cfg.budget.max_tokens
        )
    ):
        rem_turns_2 = max(0 if audited else 1, cfg.budget.max_turns - (cfg.turns_offset + t_sum))
        await _run_wave(rest_parts[:rem_turns_2])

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

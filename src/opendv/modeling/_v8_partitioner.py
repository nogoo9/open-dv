"""Transitive Z2/Z3/Z4 partition closure scoping and parallel Gate V8 critic reduction."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any, Final

from opendv.modeling._mmad_critics import (
    anonymize_horizon_verdict,
    normalize_horizon_verdict,
    parse_critic_verdict,
)
from opendv.modeling._v8_anchor import validate_v8_promoted_constraints
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    ModelingTurnResult,
)
from opendv.modeling.prompts import build_v8_prompt, scan_fragility_surface
from opendv.models.diagnostics import (
    AntiPatternJustification,
    BucketAOperatorCall,
    HorizonCriticVerdict,
    HorizonQuestion,
    PromotedConstraintFinding,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import FragilitySurfaceSummary, ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
)

_CLASSIFICATION_RANK: Final[dict[str, int]] = {
    "REASONABLY_STABLE": 0,
    "NEEDS_STEER": 1,
    "HUMAN_REVIEW_REQUIRED": 2,
}


def ref_tids_for_ir(ir: CertifiedVaultIR) -> set[str]:
    """Return all source table_ids referenced across CertifiedVaultIR entities."""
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


def scope_profiles_for_ir(
    profiles: Sequence[SourceProfile],
    ir: CertifiedVaultIR,
) -> list[SourceProfile]:
    """Scope SourceProfile tables and overlaps to table_ids referenced by ir."""
    tids = ref_tids_for_ir(ir)
    if not tids:
        return []
    out: list[SourceProfile] = []
    for prof in profiles:
        if not (tables := [t for t in prof.tables if t.table_id in tids]):
            continue
        ovs = [
            o
            for o in prof.pk_containment_overlaps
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


def build_scoped_partition_ir(
    ir: CertifiedVaultIR,
    *,
    owned: frozenset[str],
    initial_bh: frozenset[str],
    justs: list[AntiPatternJustification],
    hub_map: dict[str, CertifiedHubSpec],
    link_map: dict[str, CertifiedLinkSpec],
    sat_map: dict[str, CertifiedSatelliteSpec],
) -> tuple[CertifiedVaultIR, frozenset[str]]:
    """Build transitive multi-hop Z2/Z3/Z4 closure scoped CertifiedVaultIR for a partition."""
    pb_names: set[str] = set()
    for pb in ir.pit_bridges:
        if (
            pb.root_hub in owned
            or any(t in owned for t in pb.target_satellites_or_links)
            or any(hp.link_name in owned for hp in pb.hops)
            or (pb.recursive_hal_link is not None and pb.recursive_hal_link in owned)
        ):
            pb_names.add(pb.object_name)

    bv_names: set[str] = set()
    changed = True
    while changed:
        changed = False
        anchor_set = owned | pb_names | bv_names
        for bv in ir.business_rule_sats:
            if bv.sat_name in bv_names:
                continue
            if bv.parent_name in anchor_set or any(
                inp.entity_name in anchor_set for inp in bv.inputs
            ):
                bv_names.add(bv.sat_name)
                changed = True

    z3_and_owned = owned | pb_names | bv_names
    mv_names = {
        mv.view_name
        for mv in ir.information_marts
        if mv.root_entity in z3_and_owned or any(je in z3_and_owned for je in mv.joined_entities)
    }

    referenced: set[str] = set(z3_and_owned) | mv_names | {
        j.entity_name for j in justs if j.entity_name
    }
    pb_by_name = {pb.object_name: pb for pb in ir.pit_bridges}
    bv_by_name = {bv.sat_name: bv for bv in ir.business_rule_sats}
    mv_by_name = {mv.view_name: mv for mv in ir.information_marts}

    max_iters = max(
        8,
        len(ir.pit_bridges) + len(ir.business_rule_sats) + len(ir.information_marts) + 4,
    )
    for _ in range(max_iters):
        before = len(referenced)
        for name in list(referenced):
            if (pb_hit := pb_by_name.get(name)) is not None:
                pb_names.add(name)
                referenced.add(pb_hit.root_hub)
                referenced.update(pb_hit.target_satellites_or_links)
                referenced.update(hp.link_name for hp in pb_hit.hops)
                if pb_hit.recursive_hal_link:
                    referenced.add(pb_hit.recursive_hal_link)
            if (bv_hit := bv_by_name.get(name)) is not None:
                bv_names.add(name)
                referenced.add(bv_hit.parent_name)
                referenced.update(inp.entity_name for inp in bv_hit.inputs)
            if (mv_hit := mv_by_name.get(name)) is not None:
                mv_names.add(name)
                referenced.add(mv_hit.root_entity)
                referenced.update(mv_hit.joined_entities)
            if (sat_hit := sat_map.get(name)) is not None:
                referenced.add(sat_hit.parent_name)
            if (lnk_hit := link_map.get(name)) is not None:
                referenced.update(p.hub_name for p in lnk_hit.participants)
                if lnk_hit.driving_hub:
                    referenced.add(lnk_hit.driving_hub)
        if len(referenced) == before:
            break

    bh = frozenset(initial_bh | ({n for n in referenced if n in hub_map} - owned))
    scoped_hubs = [h for h in ir.hubs if h.hub_name in owned or h.hub_name in bh]
    scoped_links = [k for k in ir.links if k.link_name in owned or k.link_name in referenced]
    scoped_sats = [s for s in ir.satellites if s.sat_name in owned or s.sat_name in referenced]
    scoped_pbs = [pb for pb in ir.pit_bridges if pb.object_name in pb_names]
    scoped_bvs = [bv for bv in ir.business_rule_sats if bv.sat_name in bv_names]
    scoped_mvs = [mv for mv in ir.information_marts if mv.view_name in mv_names]

    tmp = ir.model_copy(
        update={
            "hubs": scoped_hubs,
            "links": scoped_links,
            "satellites": scoped_sats,
            "pit_bridges": scoped_pbs,
            "business_rule_sats": scoped_bvs,
            "information_marts": scoped_mvs,
            "justifications": justs,
        }
    )
    tids = ref_tids_for_ir(tmp)
    scoped_triage = [
        ct for ct in ir.column_triage if ct.table_id in tids or ct.target_ref in referenced
    ]
    ref_targets = referenced | {ct.target_ref for ct in scoped_triage if ct.target_ref}
    scoped_refs = [rt for rt in ir.reference_tables if rt.ref_name in ref_targets]
    active_hl = owned | bh | {k.link_name for k in scoped_links}
    scoped_ports = [
        lp
        for lp in ir.logical_ports
        if lp.port_view_name in referenced or lp.entity_name in active_hl
    ]
    scoped_mounts = [
        mc
        for mc in ir.mounted_contracts
        if mc.entity_name in (owned | bh)
        or any(lp.port_view_name in referenced for lp in mc.logical_ports)
        or (
            mc.hub_contract is not None
            and any(lp.port_view_name in referenced for lp in mc.hub_contract.exported_ports)
        )
    ]
    scoped = tmp.model_copy(
        update={
            "bronze_tables": [bt for bt in ir.bronze_tables if bt.source_table_id in tids],
            "staging_views": [sv for sv in ir.staging_views if sv.source_table_id in tids],
            "reference_tables": scoped_refs,
            "column_triage": scoped_triage,
            "logical_ports": scoped_ports,
            "mounted_contracts": scoped_mounts,
        }
    )
    return scoped, bh


def has_fragility_signals(frag: FragilitySurfaceSummary) -> bool:
    """Return True if FragilitySurfaceSummary contains at least one non-empty surface list."""
    return any(
        (
            frag.hub_bks,
            frag.link_arities,
            frag.single_active_sats,
            frag.narrow_numeric_cols,
            frag.bitemporal_gaps,
            frag.candidate_alt_bks,
        )
    )


def count_fragility_stars(
    frag: FragilitySurfaceSummary,
    stars: Sequence[Sequence[str]],
    scoped_ir: CertifiedVaultIR,
) -> int:
    """Count non-empty fragility stars within a partition."""
    if not has_fragility_signals(frag):
        return 0
    if len(stars) <= 1:
        return max(1, len(stars))
    flagged_ents: set[str] = set()
    for item in frag.hub_bks:
        raw = item.removeprefix("LOCKED:").split(":", 1)[0]
        flagged_ents.add(raw.split("(", 1)[0])
    for item in frag.link_arities:
        flagged_ents.add(item.split("[", 1)[0])
    for item in frag.single_active_sats:
        flagged_ents.add(item.split("->", 1)[0])
    for item in frag.narrow_numeric_cols:
        flagged_ents.add(item.split(".", 1)[0])
    flagged_ents.update(frag.bitemporal_gaps)
    alt_tids = {item.rsplit(".", 1)[0] for item in frag.candidate_alt_bks if "." in item}
    if alt_tids:
        for h in scoped_ir.hubs:
            if any(sb.table_id in alt_tids for sb in h.source_bindings):
                flagged_ents.add(h.hub_name)
        for s in scoped_ir.satellites:
            if s.source_table_id in alt_tids or any(
                sb.table_id in alt_tids for sb in s.source_bindings
            ):
                flagged_ents.add(s.sat_name)
    cnt = sum(1 for st in stars if set(st) & flagged_ents)
    return max(1, cnt)


def reduce_v8_verdicts(
    ir: CertifiedVaultIR,
    partitions: Sequence[Any],
    audited: Sequence[tuple[Any, HorizonCriticVerdict]],
    *,
    compaction_applied: bool | None = None,
) -> HorizonCriticVerdict:
    """Deterministically reduce per-partition V8 verdicts into a single HorizonCriticVerdict."""
    if not audited:
        total_stars = sum(int(getattr(p, "total_fragility_stars", 0)) for p in partitions)
        return HorizonCriticVerdict(
            score=100 if total_stars == 0 else 0,
            classification="REASONABLY_STABLE" if total_stars == 0 else "HUMAN_REVIEW_REQUIRED",
            evaluated_ir_sha256=sha256_jcs(ir.model_dump(mode="json")),
            entity_coverage_ratio=1.0 if total_stars == 0 else 0.0,
            compaction_applied=bool(compaction_applied),
        )

    worst_cls = max(
        (v.classification for _, v in audited),
        key=lambda c: _CLASSIFICATION_RANK[c],
    )
    min_score = min(v.score for _, v in audited)

    absorbed = list(dict.fromkeys(x for _, v in audited for x in v.absorbed_natively))
    watchlist = list(dict.fromkeys(x for _, v in audited for x in v.bucket_c_watchlist))

    ops: list[BucketAOperatorCall] = []
    seen_ops: set[tuple[Any, ...]] = set()
    for _, v in audited:
        for op in v.bucket_a_ops:
            ok = (
                op.operator,
                op.target_hub,
                op.sat_name,
                op.table_id,
                op.source_column,
                tuple(sorted(op.params.items())),
            )
            if ok not in seen_ops:
                seen_ops.add(ok)
                ops.append(op)

    questions: list[HorizonQuestion] = []
    seen_q_keys: set[tuple[Any, ...]] = set()
    seen_q_ids: set[str] = set()
    for _, v in audited:
        for q in v.bucket_b_questions:
            qk = (tuple(q.entity_names), q.title)
            if qk not in seen_q_keys and q.question_id not in seen_q_ids:
                seen_q_keys.add(qk)
                seen_q_ids.add(q.question_id)
                questions.append(q)

    promoted: list[PromotedConstraintFinding] = []
    seen_pc: set[tuple[str | None, str]] = set()
    for _, v in audited:
        for pc in v.promoted_constraints:
            pk = (pc.entity_name, pc.title)
            if pk not in seen_pc:
                seen_pc.add(pk)
                promoted.append(pc)

    audited_stars = sum(int(getattr(p, "audited_fragility_stars", 0)) for p, _ in audited)
    total_stars = sum(int(getattr(p, "total_fragility_stars", 0)) for p in partitions)
    cov = max(0.0, min(1.0, audited_stars / max(1, total_stars)))
    core_count = len(ir.hubs) + len(ir.links) + len(ir.satellites)
    compacted = (
        any(v.compaction_applied for _, v in audited)
        or any(bool(getattr(p, "compaction_applied", False)) for p in partitions)
        or (core_count > 75)
        or bool(compaction_applied)
    )
    return HorizonCriticVerdict(
        score=min_score,
        classification=worst_cls,
        absorbed_natively=absorbed,
        bucket_a_ops=ops,
        bucket_b_questions=questions,
        bucket_c_watchlist=watchlist,
        promoted_constraints=promoted,
        promoted_rejected_count=sum(v.promoted_rejected_count for _, v in audited),
        evaluated_ir_sha256=sha256_jcs(ir.model_dump(mode="json")),
        entity_coverage_ratio=cov,
        compaction_applied=compacted,
    )


async def execute_v8_critic(
    *,
    run_id: str,
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    policy: CegarPolicy,
    budget: HarnessBudget,
    eff_harness: ModelingHarnessPort,
    sys_inst: str,
    guide: str,
    v8_override: str | None,
    model_overrides: Mapping[str, str],
    prefs: ModelingPreferences,
    ontology: GraphAOntology | None,
    business_context_hints: str | None,
    pack_loader: ModelingPackLoader | None,
    fragility_summary: FragilitySurfaceSummary | None,
    event_sink: ModelingEventSink | None,
    partitions: Sequence[Any],
) -> tuple[HorizonCriticVerdict, ModelingTurnResult]:
    """Execute Gate V8 concurrently across filtered fragility partitions and reduce verdicts."""
    if not partitions:
        ir_sha = sha256_jcs(ir.model_dump(mode="json"))
        empty_v = HorizonCriticVerdict(
            score=100,
            classification="REASONABLY_STABLE",
            evaluated_ir_sha256=ir_sha,
            entity_coverage_ratio=1.0,
            compaction_applied=(len(ir.hubs) + len(ir.links) + len(ir.satellites)) > 75,
        )
        return empty_v, ModelingTurnResult(
            agent_id="dv-horizon-critic",
            provider=eff_harness.provider_name,
            model_id=v8_override or "partitioned-skip",
            structured_output=empty_v,
            turns_used=0,
            total_tokens=0,
            token_count_source="reported",
        )

    async def _run_part(part: Any) -> tuple[HorizonCriticVerdict, ModelingTurnResult]:
        p_ir: CertifiedVaultIR = part.scoped_ir
        p_profs = scope_profiles_for_ir(profiles, p_ir)
        p_frag = scan_fragility_surface(p_ir, p_profs, locks, ontology)
        if len(partitions) == 1 and fragility_summary is not None:
            p_frag = fragility_summary
        prompt = build_v8_prompt(
            p_ir,
            p_frag,
            p_profs,
            locks,
            horizon_assumptions,
            ontology=ontology,
            modeling_preferences=prefs,
            business_context_hints=business_context_hints,
            guide_markdown=guide,
            pack_loader=pack_loader,
        )
        req = ModelingTurnRequest(
            run_id=run_id,
            agent_id="dv-horizon-critic",
            step="step6",
            prompt=prompt,
            system_instructions=sys_inst,
            output_schema=HorizonCriticVerdict,
            model_tier="FRONTIER_CRITIC",
            model_override=v8_override,
            cegar_policy=policy,
            role_kind="none",
            allowed_tools=[],
            budget=budget,
            cluster_id=part.cluster_id if len(partitions) > 1 else None,
            metadata={
                "model_overrides": dict(model_overrides),
                "fragility_surface": p_frag.model_dump(mode="json"),
                "table_count": sum(len(p.tables) for p in p_profs),
                **({"cluster_id": part.cluster_id} if len(partitions) > 1 else {}),
            },
        )
        res = await eff_harness.run_turn(req, event_sink=event_sink)
        raw = parse_critic_verdict(
            res, HorizonCriticVerdict, agent_id="dv-horizon-critic", run_id=run_id
        )
        normalized = normalize_horizon_verdict(raw)
        anchored = validate_v8_promoted_constraints(
            normalized,
            ir=p_ir,
            profiles=p_profs,
            locks=locks,
            horizon_assumptions=horizon_assumptions,
            ontology=ontology,
        ).model_copy(update={"compaction_applied": bool(part.compaction_applied)})
        return anonymize_horizon_verdict(anchored), res

    results = await asyncio.gather(*(_run_part(p) for p in partitions), return_exceptions=True)
    audited: list[tuple[Any, HorizonCriticVerdict]] = []
    t_sum = tok_sum = in_tok = out_tok = 0
    rep_any = False
    last_res: ModelingTurnResult | None = None
    for part, item in zip(partitions, results, strict=True):
        if isinstance(item, OpenDVError):
            raise item
        if isinstance(item, Exception):
            raise OpenDVError(
                f"Gate V8 partition '{part.cluster_id}' failed: {type(item).__name__}: {item}",
                error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                run_id=run_id,
            ) from item
        if isinstance(item, BaseException):
            raise item
        verdict, res = item
        audited.append((part, verdict))
        t_sum += res.turns_used
        tok_sum += res.total_tokens
        in_tok += res.input_tokens
        out_tok += res.output_tokens
        rep_any = rep_any or (res.token_count_source == "reported")
        last_res = res

    assert last_res is not None
    reduced = reduce_v8_verdicts(ir, partitions, audited)
    return reduced, last_res.model_copy(
        update={
            "structured_output": reduced,
            "turns_used": t_sum,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tok_sum,
            "token_count_source": "reported" if rep_any else "estimated",
        }
    )


__all__ = [
    "build_scoped_partition_ir",
    "count_fragility_stars",
    "execute_v8_critic",
    "has_fragility_signals",
    "reduce_v8_verdicts",
    "ref_tids_for_ir",
    "scope_profiles_for_ir",
]

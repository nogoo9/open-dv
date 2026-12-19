"""Gate V7 Semantic Critic and Gate V8 Frontier Horizon Critic runners."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from opendv.modeling._critic_partitioner import (
    CLUSTER_REVIEW_ENTITY_TRIGGER,
    MAX_CLUSTER_OWNED_ENTITIES,
    V7ExecSpec,
    execute_v7_critic,
    partition_vault_for_critic,
    total_core_entities,
)
from opendv.modeling._mmad_critics import (
    anonymize_horizon_verdict,
    normalize_horizon_verdict,
    parse_critic_verdict,
    resolve_effective_critic_harness,
)
from opendv.modeling._modeling_progress import stage_label_for
from opendv.modeling._progress_preview import emit_ctx_draft_preview, emit_ctx_progress
from opendv.modeling._v8_anchor import validate_v8_promoted_constraints
from opendv.modeling._v8_partitioner import execute_v8_critic
from opendv.modeling._waiver_rubric import (
    audit_v6b_justifications,
    finalize_v6b_report_and_draft,
)
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    ModelingTurnResult,
    enforce_v7_tier_lock,
)
from opendv.modeling.prompts import (
    _load_pack_text,
    build_v8_prompt,
    resolve_modeling_guide,
    scan_fragility_surface,
)
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import FragilitySurfaceSummary, ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import (
    CEGAR_POLICY_SPECS,
    CegarPolicy,
    HarnessBudget,
    ModelTier,
    compute_cegar_energy,
)
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.verifier.ports import VerifierContext, VerifierReport


async def run_v7_semantic_critic(
    *,
    run_id: str,
    ir: CertifiedVaultIR,
    verifier_report: VerifierReport,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    policy: CegarPolicy,
    budget: HarnessBudget,
    harness: ModelingHarnessPort,
    secondary_critic_harness: ModelingHarnessPort | None = None,
    turns_used_offset: int = 0,
    tokens_used_offset: int = 0,
    v7_critic_tier: ModelTier = "FRONTIER_CRITIC",
    model_overrides: Mapping[str, str] | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    business_context_hints: str | None = None,
    guide_markdown: str | None = None,
    pack_loader: ModelingPackLoader | None = None,
    fragility_summary: FragilitySurfaceSummary | None = None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    prior_v8_verdict: HorizonCriticVerdict | None = None,
    event_sink: ModelingEventSink | None = None,
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    answered_dedup_keys: Sequence[str] = (),
    telemetry: dict[str, Any] | None = None,
) -> tuple[SemanticCriticVerdict, ModelingTurnResult]:
    """Execute Gate V7 (@dv-semantic-critic) with M-MAD gating, pairing, and clustering."""
    enforce_v7_tier_lock(policy, v7_critic_tier)
    eff_tier: ModelTier = "FRONTIER_CRITIC" if policy == "strict" else v7_critic_tier
    prefs = modeling_preferences or ModelingPreferences()
    eff_h, paired = resolve_effective_critic_harness(
        harness, secondary_critic_harness, mode=prefs.cross_provider_critics, run_id=run_id
    )
    guide, _ = resolve_modeling_guide(guide_markdown, pack_loader)
    sys_inst = _load_pack_text("dv-semantic-critic", pack_loader=pack_loader)
    ovr = model_overrides or {}
    v7_ovr = (ovr.get("dv-semantic-critic") or ovr.get(eff_tier) or "").strip() or None
    cfg = V7ExecSpec(
        run_id=run_id, ontology=ontology, policy=policy, budget=budget, harness=eff_h,
        paired=paired, tier=eff_tier, override=v7_ovr, sys_inst=sys_inst, guide=guide, ovr=ovr,
        prefs=prefs, hints=business_context_hints, loader=pack_loader, frag=fragility_summary,
        assumptions=horizon_assumptions, prior_v8=prior_v8_verdict, sink=event_sink,
        decs=active_modeling_decisions, dedup_keys=answered_dedup_keys, telemetry=telemetry,
        turns_offset=turns_used_offset, tokens_offset=tokens_used_offset,
    )
    return await execute_v7_critic(ir, verifier_report, profiles, cfg)


async def run_v8_horizon_critic(
    *,
    run_id: str,
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    policy: CegarPolicy,
    budget: HarnessBudget,
    harness: ModelingHarnessPort,
    secondary_critic_harness: ModelingHarnessPort | None = None,
    ontology: GraphAOntology | None = None,
    model_overrides: Mapping[str, str] | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    business_context_hints: str | None = None,
    guide_markdown: str | None = None,
    pack_loader: ModelingPackLoader | None = None,
    fragility_summary: FragilitySurfaceSummary | None = None,
    event_sink: ModelingEventSink | None = None,
) -> tuple[HorizonCriticVerdict, ModelingTurnResult]:
    """Execute single-pass Gate V8 (@dv-horizon-critic) at FRONTIER_CRITIC tier."""
    prefs = modeling_preferences or ModelingPreferences()
    eff_h, _ = resolve_effective_critic_harness(
        harness, secondary_critic_harness, mode=prefs.cross_provider_critics, run_id=run_id
    )
    guide, _ = resolve_modeling_guide(guide_markdown, pack_loader)
    sys_inst = _load_pack_text("dv-horizon-critic", pack_loader=pack_loader)
    ovr = model_overrides or {}
    v8_ovr = (ovr.get("dv-horizon-critic") or ovr.get("FRONTIER_CRITIC") or "").strip() or None
    core_entities = total_core_entities(ir)
    if core_entities > CLUSTER_REVIEW_ENTITY_TRIGGER:
        parts = partition_vault_for_critic(
            ir,
            profiles=profiles,
            locks=locks,
            ontology=ontology,
            v8_fragility_filter=True,
        )
        return await execute_v8_critic(
            run_id=run_id,
            ir=ir,
            profiles=profiles,
            locks=locks,
            horizon_assumptions=horizon_assumptions,
            policy=policy,
            budget=budget,
            eff_harness=eff_h,
            sys_inst=sys_inst,
            guide=guide,
            v8_override=v8_ovr,
            model_overrides=ovr,
            prefs=prefs,
            ontology=ontology,
            business_context_hints=business_context_hints,
            pack_loader=pack_loader,
            fragility_summary=fragility_summary,
            event_sink=event_sink,
            partitions=parts,
        )

    frag = fragility_summary or scan_fragility_surface(ir, profiles, locks, ontology)
    prompt = build_v8_prompt(
        ir, frag, profiles, locks, horizon_assumptions, ontology=ontology,
        modeling_preferences=prefs, business_context_hints=business_context_hints,
        guide_markdown=guide, pack_loader=pack_loader,
    )
    req = ModelingTurnRequest(
        run_id=run_id, agent_id="dv-horizon-critic", step="step6", prompt=prompt,
        system_instructions=sys_inst, output_schema=HorizonCriticVerdict,
        model_tier="FRONTIER_CRITIC", model_override=v8_ovr, cegar_policy=policy,
        role_kind="none", allowed_tools=[], budget=budget,
        metadata={
            "model_overrides": dict(ovr),
            "fragility_surface": frag.model_dump(mode="json"),
            "table_count": sum(len(p.tables) for p in profiles),
        },
    )
    res = await eff_h.run_turn(req, event_sink=event_sink)
    raw = parse_critic_verdict(
        res, HorizonCriticVerdict, agent_id="dv-horizon-critic", run_id=run_id
    )
    normalized = normalize_horizon_verdict(raw)
    anchored = validate_v8_promoted_constraints(
        normalized,
        ir=ir,
        profiles=profiles,
        locks=locks,
        horizon_assumptions=horizon_assumptions,
        ontology=ontology,
    ).model_copy(update={"compaction_applied": core_entities > MAX_CLUSTER_OWNED_ENTITIES})
    return anonymize_horizon_verdict(anchored), res


async def evaluate_v7_and_v6b(
    *,
    run_id: str,
    draft_l1: DraftVaultIR,
    cert_ir: CertifiedVaultIR,
    report: VerifierReport,
    base_ctx: VerifierContext,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    policy: CegarPolicy,
    budget: HarnessBudget,
    harness: ModelingHarnessPort,
    secondary_critic_harness: ModelingHarnessPort | None = None,
    turns_used_offset: int = 0,
    tokens_used_offset: int = 0,
    v7_critic_tier: ModelTier = "FRONTIER_CRITIC",
    model_overrides: Mapping[str, str] | None,
    modeling_preferences: ModelingPreferences,
    business_context_hints: str | None,
    guide_markdown: str | None,
    pack_loader: ModelingPackLoader | None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    prior_v8_verdict: HorizonCriticVerdict | None,
    event_sink: ModelingEventSink | None,
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    answered_dedup_keys: Sequence[str] = (),
    telemetry: dict[str, Any] | None = None,
) -> tuple[
    DraftVaultIR, CertifiedVaultIR, VerifierReport, SemanticCriticVerdict | None, int, int, int, str
]:
    """Run V7 critic (when eligible), audit V6b waivers, and return updated IR/report/counters."""
    pspec = CEGAR_POLICY_SPECS[policy]
    if policy == "symbolic_only" or report.v1_v6_fail_count > 0 or pspec.v7_floor is None:
        e = compute_cegar_energy(report.v1_v6_fail_count, report.v6b_fail_count, policy=policy)
        return draft_l1, cert_ir, report, None, e, 0, 0, "estimated"

    v7_v, v7_res = await run_v7_semantic_critic(
        run_id=run_id, ir=cert_ir, verifier_report=report, profiles=profiles, ontology=ontology,
        policy=policy, budget=budget, harness=harness,
        secondary_critic_harness=secondary_critic_harness,
        turns_used_offset=turns_used_offset, tokens_used_offset=tokens_used_offset,
        v7_critic_tier=v7_critic_tier, model_overrides=model_overrides,
        modeling_preferences=modeling_preferences, business_context_hints=business_context_hints,
        guide_markdown=guide_markdown, pack_loader=pack_loader,
        horizon_assumptions=horizon_assumptions, prior_v8_verdict=prior_v8_verdict,
        event_sink=event_sink, active_modeling_decisions=active_modeling_decisions,
        answered_dedup_keys=answered_dedup_keys, telemetry=telemetry,
    )
    draft_l1, cert_ir, upd_report, energy_e = finalize_v6b_report_and_draft(
        draft_l1=draft_l1, cert_ir=cert_ir, v7_verdict=v7_v, report=report, base_ctx=base_ctx,
        ontology=ontology, policy=policy, modeling_preferences=modeling_preferences,
        active_decisions=active_modeling_decisions,
    )
    return (
        draft_l1, cert_ir, upd_report, v7_v, energy_e,
        v7_res.turns_used, v7_res.total_tokens, v7_res.token_count_source,
    )


async def score_v7_step(
    ctx: Any,
    draft_l1: DraftVaultIR,
    cert_ir: CertifiedVaultIR,
    report: VerifierReport,
    *,
    attempt: int = 1,
    max_attempts: int = 1,
    answered_dedup_keys: Sequence[str] = (),
) -> tuple[DraftVaultIR, CertifiedVaultIR, VerifierReport, SemanticCriticVerdict | None, int]:
    """Execute evaluate_v7_and_v6b using RunCtx and accumulate token/turn counters."""
    req = ctx.req
    dl1, cir, rep, v7_v, e, t, tok, src = await evaluate_v7_and_v6b(
        run_id=req.run_id, draft_l1=draft_l1, cert_ir=cert_ir, report=report,
        base_ctx=ctx.base_ctx, profiles=req.profiles, ontology=req.ontology, policy=req.policy,
        budget=ctx.budget, harness=ctx.harness,
        secondary_critic_harness=req.secondary_critic_harness,
        turns_used_offset=ctx.turns_used, tokens_used_offset=ctx.tokens_used,
        v7_critic_tier=req.v7_critic_tier, model_overrides=req.model_overrides,
        modeling_preferences=req.modeling_preferences,
        business_context_hints=req.business_context_hints, guide_markdown=ctx.guide_text,
        pack_loader=req.pack_loader, horizon_assumptions=ctx.assumptions,
        prior_v8_verdict=ctx.prior_v8_verdict, event_sink=ctx.sink,
        active_modeling_decisions=req.active_modeling_decisions,
        answered_dedup_keys=answered_dedup_keys, telemetry=ctx.telemetry,
    )
    ctx.turns_used += t
    ctx.tokens_used += tok
    if src == "reported":
        ctx.tok_source = "reported"
    if v7_v is not None:
        emit_ctx_draft_preview(
            ctx, cir, attempt=attempt, max_attempts=max_attempts,
            report=rep, v7_score=v7_v.score, energy_e=e,
        )
        emit_ctx_progress(
            ctx, phase="v7_critic", stage_id="S6-04", stage=stage_label_for("v7_critic", attempt),
            attempt=attempt, max_attempts=max_attempts, item_kind="critic",
            item_label=f"V7 Semantic Critic ({v7_v.score}/100)", cert_ir=cir, report=rep,
            energy_e=e, v7_score=v7_v.score, recent_items=list(v7_v.findings[:10]),
            refresh_preview=True,
        )
    return dl1, cir, rep, v7_v, e


__all__ = [
    "audit_v6b_justifications",
    "evaluate_v7_and_v6b",
    "run_v7_semantic_critic",
    "run_v8_horizon_critic",
    "score_v7_step",
]

"""Stage-3A L1/delta overlay and conditional Stage-3B orchestration for modeling/engine.py."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import opendv.modeling._engine_helpers as eh
from opendv.modeling._stage3b_z3 import run_stage3b_z3_synthesis, should_run_stage3b
from opendv.models.business_vault import DraftMartViewSpec
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.verifier.l1_codemods import (
    merge_mounted_contracts,
    overlay_delta_onto_prior_ir,
    run_l1_codemods,
)


def run_l1_and_overlay(
    ctx: eh.RunCtx,
    draft: DraftVaultIR,
    *,
    draft_marts: Sequence[DraftMartViewSpec] = (),
) -> tuple[DraftVaultIR, CertifiedVaultIR]:
    """Run L1 codemods on the dirty slice and overlay clean Wave-N entities from prior_ir."""
    eff_dirty = (
        tuple(ctx.req.dirty_table_ids)
        if ctx.req.dirty_table_ids and not ctx.req.full_rebuild and ctx.req.wave.prior_certified_ir
        else None
    )
    if ctx.req.mounted_contracts or draft.mounted_contracts:
        draft = draft.model_copy(
            update={
                "mounted_contracts": merge_mounted_contracts(
                    [*draft.mounted_contracts, *ctx.req.mounted_contracts]
                )
            }
        )
    dl1, cir, _ = run_l1_codemods(
        draft,
        profiles=ctx.req.profiles,
        ontology=ctx.req.ontology,
        locks=ctx.req.wave.evolution_locks,
        prior_ir=None if ctx.req.full_rebuild else ctx.req.wave.prior_certified_ir,
        cdc_volatility_by_table=ctx.base_ctx.cdc_volatility_by_table,
        fk_turnover_by_table=ctx.base_ctx.fk_turnover_by_table,
        entity_count_overrides=ctx.base_ctx.entity_count_overrides,
        modeling_preferences=ctx.req.modeling_preferences,
        dirty_table_ids=eff_dirty,
        draft_marts=draft_marts,
    )
    if eff_dirty or ctx.req.mounted_contracts or ctx.req.full_rebuild:
        cir, plan = overlay_delta_onto_prior_ir(
            cir,
            ctx.req.wave.prior_certified_ir,
            dirty_table_ids=eff_dirty or (),
            profiles=ctx.req.profiles,
            locks=ctx.req.wave.evolution_locks,
            mounted_contracts=ctx.req.mounted_contracts,
            full_rebuild=ctx.req.full_rebuild,
        )
        ctx.telemetry["delta_synthesis_plan"] = plan.model_dump(mode="json")
    return dl1, cir


async def maybe_run_stage3b(
    ctx: eh.RunCtx,
    draft_l1: DraftVaultIR,
    cert_ir: CertifiedVaultIR,
    *,
    attempt: int,
) -> tuple[DraftVaultIR, CertifiedVaultIR]:
    """Conditionally run Stage-3B Zone-3 synthesis right after Stage-3A L1 + delta overlay."""
    cqs = ctx.req.competency_questions or tuple(ctx.req.ontology.competency_questions)
    prior_ir = None if ctx.req.full_rebuild else ctx.req.wave.prior_certified_ir
    prior_mounts = prior_ir.mounted_contracts if prior_ir is not None else ()
    mounts = tuple(
        merge_mounted_contracts(
            [*prior_mounts, *draft_l1.mounted_contracts, *ctx.req.mounted_contracts]
        )
    )
    plan_dict = ctx.telemetry.get("delta_synthesis_plan")
    inv_z3 = plan_dict.get("invalidated_z3_names", ()) if isinstance(plan_dict, Mapping) else ()
    prior_z3_names = (
        {pb.object_name for pb in prior_ir.pit_bridges}
        | {bv.sat_name for bv in prior_ir.business_rule_sats}
        if prior_ir is not None
        else set()
    )
    has_invalidated_z3 = bool(set(inv_z3) & prior_z3_names)
    has_prior_or_invalidated_z3 = bool(
        has_invalidated_z3
        or (prior_ir is not None and (prior_ir.pit_bridges or prior_ir.business_rule_sats))
    )
    has_z3_rules = bool(
        draft_l1.pits
        or draft_l1.bridges
        or draft_l1.business_rule_sats
        or cert_ir.business_rule_sats
        or has_prior_or_invalidated_z3
    )
    sharded = bool(ctx.telemetry.get("sharded", False))
    if not should_run_stage3b(
        stage3a_sharded=sharded,
        table_count=int(ctx.telemetry.get("table_count", 0)),
        column_count=int(ctx.telemetry.get("column_count", 0)),
        mounted_contracts=mounts,
        competency_questions=cqs,
        has_zone3_consumer=ctx.req.has_zone3_consumer or has_invalidated_z3,
        has_zone3_rules=has_z3_rules,
    ):
        return draft_l1, cert_ir

    updated_draft, patch, t_used, tok_used, t_src = await run_stage3b_z3_synthesis(
        draft_l1,
        certified_ir=cert_ir,
        ontology=ctx.req.ontology,
        competency_questions=cqs,
        mounted_contracts=mounts,
        run_id=ctx.req.run_id,
        attempt=attempt,
        policy=ctx.req.policy,
        budget=ctx.budget,
        harness=ctx.harness,
        pack_loader=ctx.req.pack_loader,
        model_overrides=ctx.req.model_overrides,
        event_sink=ctx.sink,
        turns_used=ctx.turns_used,
        tokens_used=ctx.tokens_used,
    )
    ctx.turns_used += t_used
    ctx.tokens_used += tok_used
    if t_src == "reported":
        ctx.tok_source = "reported"
    ctx.telemetry["stage3b_invoked"] = True
    ctx.telemetry["stage3b_patch_counts"] = {
        "pits": len(patch.pits),
        "bridges": len(patch.bridges),
        "business_rule_sats": len(patch.business_rule_sats),
        "links": len(patch.links),
        "information_marts": len(patch.information_marts),
    }
    if patch.information_marts:
        ctx.telemetry["stage3b_draft_marts"] = [m.mart_name for m in patch.information_marts]
    if t_used == 0 and not (
        patch.pits
        or patch.bridges
        or patch.business_rule_sats
        or patch.links
        or patch.information_marts
    ):
        if ctx.tokens_used >= ctx.budget.max_tokens or (
            ctx.req.policy != "symbolic_only" and ctx.turns_used >= ctx.budget.max_turns
        ):
            ctx.telemetry["stage3b_invoked"] = False
            ctx.telemetry["stage3b_skipped_budget"] = True
        return draft_l1, cert_ir
    return run_l1_and_overlay(ctx, updated_draft, draft_marts=patch.information_marts)


__all__ = ["maybe_run_stage3b", "run_l1_and_overlay"]

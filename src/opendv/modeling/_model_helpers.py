"""Extracted wave-delta, horizon question, and V7 waiver helpers for modeling.models."""

from __future__ import annotations

from opendv.models.diagnostics import HorizonOptionSpec, HorizonQuestion
from opendv.models.project import EvolutionLockSpec
from opendv.models.vault_ir_certified import CertifiedVaultIR, SchemaWaveDelta
from opendv.models.wire_dtos_vault import SemanticCriticVerdict


def attach_wave_delta(
    ir: CertifiedVaultIR,
    *,
    prior_ir: CertifiedVaultIR | None,
    locks: EvolutionLockSpec | None,
    force_refresh: bool = False,
) -> CertifiedVaultIR:
    """Attach SchemaWaveDelta onto Wave 2+ CertifiedVaultIR when not already populated."""
    if ir.wave_number < 2 or (ir.wave_delta is not None and not force_refresh):
        return ir
    from_wave = (
        prior_ir.wave_number
        if prior_ir
        else (locks.wave_number if locks else ir.wave_number - 1)
    )
    prior_hubs = (
        {h.hub_name for h in prior_ir.hubs}
        if prior_ir
        else set(locks.locked_hub_bks if locks else ())
    )
    prior_links = (
        {lnk.link_name for lnk in prior_ir.links}
        if prior_ir
        else set(locks.locked_links if locks else ())
    )
    prior_sats = (
        {s.sat_name for s in prior_ir.satellites}
        if prior_ir
        else set(locks.locked_sat_hash_diffs if locks else ())
    )

    added_entities = sorted(
        [h.hub_name for h in ir.hubs if h.hub_name not in prior_hubs]
        + [lnk.link_name for lnk in ir.links if lnk.link_name not in prior_links]
        + [
            s.sat_name
            for s in ir.satellites
            if s.sat_name not in prior_sats and not s.extends_sat_name
        ]
    )
    added_exts = sorted(
        s.sat_name
        for s in ir.satellites
        if s.extends_sat_name is not None and s.sat_name not in prior_sats
    )
    locked_entities = sorted(prior_hubs | prior_links | prior_sats)
    delta = SchemaWaveDelta(
        from_wave=max(1, from_wave),
        to_wave=ir.wave_number,
        added_entities=added_entities,
        added_sat_extensions=added_exts,
        locked_entities=locked_entities,
    )
    return ir.model_copy(update={"wave_delta": delta})


def make_v8_low_score_question(score: int) -> HorizonQuestion:
    """Build Steward Accept vs Steer HorizonQuestion when V8 score < 85."""
    return HorizonQuestion(
        question_id="hq-v8-low-score",
        brk_code="BRK-01",
        title=f"Horizon resilience score {score}/100 requires Steward review",
        prompt=(
            f"V8 Horizon Critic scored architectural resilience at {score}/100 (< 85). "
            "Accept the current schema as-is or steer for revision."
        ),
        options=[
            HorizonOptionSpec(
                option_id="accept",
                label="Accept schema",
                description="Accept current schema and record horizon boundary assumption.",
                implications="Proceeds to seal and target emission.",
            ),
            HorizonOptionSpec(
                option_id="steer",
                label="Steer schema",
                description="Hold and steer schema architecture before certification.",
                implications="Allows Steward guidance or structural hints before sealing.",
            ),
        ],
        impact_summary="Gates Horizon resilience scores below 85/100 for Steward review.",
    )


def preserve_v7_waivers(
    steered_cert: CertifiedVaultIR,
    best_cert: CertifiedVaultIR,
    v7_verdict: SemanticCriticVerdict | None,
) -> CertifiedVaultIR:
    """Re-apply V7-reviewed waiver flags onto steered CertifiedVaultIR."""
    approved = {j.waiver_id for j in best_cert.justifications if j.reviewed_by_v7}
    if v7_verdict is not None:
        approved.update(v7_verdict.accepted_waiver_ids)
    if not approved:
        return steered_cert
    return steered_cert.model_copy(
        update={
            "justifications": [
                j.model_copy(update={"reviewed_by_v7": True})
                if j.waiver_id in approved
                else j
                for j in steered_cert.justifications
            ]
        }
    )


__all__ = [
    "attach_wave_delta",
    "make_v8_low_score_question",
    "preserve_v7_waivers",
]

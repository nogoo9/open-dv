"""Horizon V8 JCS digest matching and gate status evaluator (Layer 2)."""

from __future__ import annotations

from typing import Literal

from opendv.models.constraints import V8HorizonSummary
from opendv.models.diagnostics import HorizonCriticVerdict
from opendv.models.json_hasher import sha256_jcs
from opendv.models.vault_ir_certified import CertifiedVaultIR


def evaluate_horizon_v8(
    ir: CertifiedVaultIR,
    *,
    v8_run_id: str | None = None,
    v8_verdict: HorizonCriticVerdict | None = None,
    v8_ir_sha256: str | None = None,
    wave_status: Literal["OPEN", "SEALED"] = "OPEN",
    ir_sha256: str | None = None,
) -> V8HorizonSummary:
    """Evaluate Horizon V8 availability and staleness against CertifiedVaultIR JCS SHA-256."""
    vault_ir_sha256 = ir_sha256 or sha256_jcs(ir.model_dump(mode="json"))
    sha_matches = (
        v8_verdict is not None
        and v8_ir_sha256 is not None
        and v8_ir_sha256 == vault_ir_sha256
    )

    if wave_status == "SEALED":
        stale_reason = (
            f"V8 verdict IR digest ({v8_ir_sha256 or 'missing'}) does not match "
            f"current CertifiedVaultIR ({vault_ir_sha256})."
            if v8_verdict is not None and not sha_matches
            else None
        )
        return V8HorizonSummary(
            status="LOCKED_SEALED",
            run_id=v8_run_id,
            verdict=v8_verdict if sha_matches else None,
            stale_reason=stale_reason,
        )

    if v8_verdict is not None:
        if sha_matches:
            return V8HorizonSummary(
                status="AVAILABLE",
                run_id=v8_run_id,
                verdict=v8_verdict,
                stale_reason=None,
            )
        return V8HorizonSummary(
            status="STALE",
            run_id=v8_run_id,
            verdict=None,
            stale_reason=(
                f"V8 verdict IR digest ({v8_ir_sha256 or 'missing'}) does not match "
                f"current CertifiedVaultIR ({vault_ir_sha256})."
            ),
        )

    if v8_run_id is not None:
        return V8HorizonSummary(
            status="NOT_RUN",
            run_id=v8_run_id,
            verdict=None,
            stale_reason=None,
        )

    return V8HorizonSummary(
        status="EXPIRED_RUNTIME",
        run_id=None,
        verdict=None,
        stale_reason=None,
    )

"""Deterministic pure Bucket-A patch simulator and shared L1->symbolic verification helper."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import ValidationError

from opendv.constraints import analyze_constraints
from opendv.modeling._interrupt_policy import (
    attach_conflicting_decision_ids,
    evaluate_steered_report,
)
from opendv.modeling._model_helpers import attach_wave_delta
from opendv.modeling.verify_mode import _merge_persisted_waivers
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import ConstraintsReport, V8HorizonSummary
from opendv.models.diagnostics import (
    AntiPatternJustification,
    IRProverReport,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, ProvingRowStorePort
from opendv.models.ontology import GraphAOntology
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchCandidateResult,
    PatchSimulationReport,
)
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index, is_diagnostic_waived
from opendv.models.wire_dtos_vault import BucketAOperatorCall, SemanticCriticVerdict
from opendv.scoring import evaluate_model_score
from opendv.verifier.l1_codemods import run_l1_codemods
from opendv.verifier.ports import (
    BucketAExecutionResult,
    IRRuntimeProver,
    VerifierContext,
    VerifierReport,
)
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates

MAX_PATCH_SIMULATION_PATCHES: Final[int] = 8
MAX_PATCH_SIMULATION_OPS_PER_PATCH: Final[int] = 10
DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS: Final[float] = 15.0


@dataclass(frozen=True, slots=True)
class BucketAVerificationResult:
    """Result of executing Bucket-A L1 codemods and symbolic V1-V6b verification."""

    draft_ir: DraftVaultIR
    certified_ir: CertifiedVaultIR
    bucket_result: BucketAExecutionResult | None
    verifier_report: VerifierReport | None
    non_waivable_decision_conflict: bool = False


def verify_bucket_a_codemods(
    draft_ir: DraftVaultIR,
    *,
    bucket_a_ops: Sequence[BucketAOperatorCall] = (),
    verifier_ctx: VerifierContext,
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    persisted_waivers: Sequence[AntiPatternJustification] = (),
    best_cert: CertifiedVaultIR | None = None,
    v7_verdict: SemanticCriticVerdict | None = None,
    prover: IRRuntimeProver | None = None,
    active_decisions: Sequence[ProjectModelingDecision] = (),
    apply_wave_delta: bool = True,
    proving_row_store: ProvingRowStorePort | None = None,
) -> BucketAVerificationResult:
    """Run Bucket-A L1 codemods, symbolic V1-V6b gates, and decision conflict tagging."""
    sd, sc, bres = run_l1_codemods(
        draft_ir,
        profiles=verifier_ctx.profiles,
        ontology=verifier_ctx.ontology,
        locks=locks,
        prior_ir=prior_ir,
        bucket_a_ops=bucket_a_ops,
        cdc_volatility_by_table=verifier_ctx.cdc_volatility_by_table,
        fk_turnover_by_table=verifier_ctx.fk_turnover_by_table,
        entity_count_overrides=verifier_ctx.entity_count_overrides,
        modeling_preferences=modeling_preferences,
    )
    if bres is not None and bres.requires_bucket_b:
        return BucketAVerificationResult(
            draft_ir=sd,
            certified_ir=sc,
            bucket_result=bres,
            verifier_report=None,
            non_waivable_decision_conflict=False,
        )

    if persisted_waivers:
        sc = sc.model_copy(
            update={
                "justifications": _merge_persisted_waivers(
                    sc.justifications, persisted_waivers
                )
            }
        )
    if apply_wave_delta:
        sc = attach_wave_delta(sc, prior_ir=prior_ir, locks=locks)

    if best_cert is not None:
        sd, sc, rep = evaluate_steered_report(
            sd,
            sc,
            best_cert,
            v7_verdict,
            verifier_ctx,
            prover=prover,
            active_decisions=active_decisions,
            proving_row_store=proving_row_store,
        )
    else:
        rep = run_v1_to_v6_gates(
            sc, verifier_ctx, prover=prover, include_v6b=True,
            proving_row_store=proving_row_store,
        )
        attach_conflicting_decision_ids(
            rep, sc, ontology=verifier_ctx.ontology, active_decisions=active_decisions
        )

    non_waivable_conflict = any(
        not d.waivable and bool(d.conflicting_decision_ids)
        for d in rep.all_diagnostics
    )
    return BucketAVerificationResult(
        draft_ir=sd,
        certified_ir=sc,
        bucket_result=bres,
        verifier_report=rep,
        non_waivable_decision_conflict=non_waivable_conflict,
    )


def _effective_justifications(
    report: VerifierReport,
    persisted_waivers: Sequence[AntiPatternJustification],
    *,
    waive_all_v6b: bool,
) -> list[AntiPatternJustification]:
    out = list(persisted_waivers)
    if not waive_all_v6b:
        return out
    seen = {(j.rule_id, j.entity_name) for j in out}
    for diag in report.all_diagnostics:
        if diag.gate != "V6b" or not diag.waivable:
            continue
        key = (diag.rule_id, diag.entity_name)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            AntiPatternJustification(
                waiver_id=f"sim-waive-{diag.rule_id}-{diag.entity_name}",
                rule_id=diag.rule_id,
                entity_name=diag.entity_name,
                rationale="Waived all V6b checks for patch simulation.",
                actor="human",
                reviewed_by_v7=True,
            )
        )
    return out


def _unwaived_blocking_keys(
    report: VerifierReport,
    *,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    waive_all_v6b: bool,
) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for diag in report.all_diagnostics:
        if diag.severity not in ("BLOCKER", "ERROR"):
            continue
        if waive_all_v6b and diag.gate == "V6b" and diag.waivable:
            continue
        if is_diagnostic_waived(
            diag,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
        ):
            continue
        keys.add((diag.rule_id, diag.entity_name))
    return keys


def _active_rule_entity_pairs(
    constraints_report: ConstraintsReport,
    verifier_report: VerifierReport,
    *,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    waive_all_v6b: bool,
) -> set[tuple[str, str]]:
    active: set[tuple[str, str]] = {
        (f.rule_id, f.entity_name)
        for f in constraints_report.findings
        if f.kind == "RISK" and f.governance_status == "ACTIVE"
    }
    for diag in verifier_report.all_diagnostics:
        if diag.severity == "ADVISORY":
            continue
        if waive_all_v6b and diag.gate == "V6b" and diag.waivable:
            continue
        if is_diagnostic_waived(
            diag,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
        ):
            continue
        active.add((diag.rule_id, diag.entity_name))
    return active


def _score_ir_snapshot(
    ir: CertifiedVaultIR,
    report: VerifierReport,
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    locks: EvolutionLockSpec | None,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    prover_report: IRProverReport | None,
    v8_run_id: str | None,
    v8_verdict: object | None,
    v8_ir_sha256: str | None,
    wave_status: Literal["OPEN", "SEALED"],
    v8_summary: V8HorizonSummary | None,
) -> tuple[ConstraintsReport, float]:
    from opendv.models.diagnostics import HorizonCriticVerdict

    typed_verdict = v8_verdict if isinstance(v8_verdict, HorizonCriticVerdict) else None
    constraints_report = analyze_constraints(
        ir,
        profiles,
        ontology=ontology,
        locks=locks,
        justifications=justifications,
        horizon_assumptions=horizon_assumptions,
        v8_run_id=v8_run_id,
        v8_verdict=typed_verdict,
        v8_ir_sha256=v8_ir_sha256,
        wave_status=wave_status,
        verifier_diagnostics=report.all_diagnostics,
        has_symbolic_verifier=True,
        prover_matched_sha=prover_report is not None,
    )
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)
    score_report = evaluate_model_score(
        ir,
        signal_index,
        constraints_report,
        report.all_diagnostics,
        prover_report=prover_report,
        justifications=justifications,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        v8_summary=v8_summary or constraints_report.horizon_summary,
        has_symbolic_verifier=True,
    )
    return constraints_report, score_report.overall_score


def simulate_patch_plan(
    patches: Sequence[PatchCandidateInput],
    *,
    draft_ir: DraftVaultIR | None,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    persisted_waivers: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    baseline_ir: CertifiedVaultIR | None = None,
    baseline_v6_report: IRProverReport | None = None,
    v8_summary: V8HorizonSummary | None = None,
    waive_all_v6b: bool = False,
    timeout_seconds: float = DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS,
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
) -> PatchSimulationReport:
    """Independently simulate up to 8 Bucket-A patches against a verified DraftVaultIR baseline."""
    if draft_ir is None:
        return PatchSimulationReport(
            status="UNSIMULATABLE_NO_DRAFT_IR",
            reason="Active DraftVaultIR is required for Bucket-A patch simulation.",
        )

    if len(patches) > MAX_PATCH_SIMULATION_PATCHES:
        raise OpenDVError(
            f"Patch simulation accepts at most {MAX_PATCH_SIMULATION_PATCHES} candidate patches "
            f"(got {len(patches)}).",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    prefs = modeling_preferences or ModelingPreferences()
    base_ctx = VerifierContext(
        profiles=list(profiles),
        ontology=ontology,
        evolution_locks=locks,
        prior_certified_ir=prior_ir,
        ontology_waivers=list(ontology_waivers),
        modeling_preferences=prefs,
        persisted_waivers=list(persisted_waivers),
        active_modeling_decisions=tuple(active_modeling_decisions),
        real_row_proving=False,
    )

    try:
        base_ver = verify_bucket_a_codemods(
            draft_ir,
            bucket_a_ops=(),
            verifier_ctx=base_ctx,
            locks=locks,
            prior_ir=prior_ir,
            modeling_preferences=prefs,
            persisted_waivers=persisted_waivers,
            active_decisions=active_modeling_decisions,
            apply_wave_delta=True,
        )
    except (ValueError, ValidationError, OpenDVError) as exc:
        return PatchSimulationReport(
            status="UNSIMULATABLE_STALE_DRAFT",
            reason=f"Baseline DraftVaultIR failed post-L1 reconstruction: {exc}",
        )

    baseline_post_l1_ir = base_ver.certified_ir
    baseline_sha = sha256_jcs(baseline_post_l1_ir.model_dump(mode="json"))
    if baseline_ir is not None:
        expected_sha = sha256_jcs(baseline_ir.model_dump(mode="json"))
        if baseline_sha != expected_sha:
            return PatchSimulationReport(
                status="UNSIMULATABLE_STALE_DRAFT",
                baseline_ir_sha256=baseline_sha,
                reason=(
                    f"Post-L1 DraftVaultIR digest ({baseline_sha}) does not match "
                    f"baseline CertifiedVaultIR ({expected_sha})."
                ),
            )

    base_report = base_ver.verifier_report
    assert base_report is not None
    base_justs = _effective_justifications(
        base_report, persisted_waivers, waive_all_v6b=waive_all_v6b
    )
    base_v8_run_id = v8_summary.run_id if v8_summary is not None else None
    base_v8_verdict = v8_summary.verdict if v8_summary is not None else None
    base_v8_sha = (
        baseline_sha
        if (
            v8_summary is not None
            and v8_summary.status in ("AVAILABLE", "LOCKED_SEALED")
            and v8_summary.verdict is not None
        )
        else None
    )
    wave_status: Literal["OPEN", "SEALED"] = (
        "SEALED"
        if v8_summary is not None and v8_summary.status == "LOCKED_SEALED"
        else "OPEN"
    )
    base_constraints, baseline_score = _score_ir_snapshot(
        baseline_post_l1_ir,
        base_report,
        profiles=profiles,
        ontology=ontology,
        locks=locks,
        justifications=base_justs,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        prover_report=baseline_v6_report,
        v8_run_id=base_v8_run_id,
        v8_verdict=base_v8_verdict,
        v8_ir_sha256=base_v8_sha,
        wave_status=wave_status,
        v8_summary=v8_summary,
    )
    base_blocking = _unwaived_blocking_keys(
        base_report,
        justifications=baseline_post_l1_ir.justifications,
        ontology_waivers=ontology_waivers,
        waive_all_v6b=waive_all_v6b,
    )
    base_active = _active_rule_entity_pairs(
        base_constraints,
        base_report,
        justifications=[*baseline_post_l1_ir.justifications, *base_justs],
        ontology_waivers=ontology_waivers,
        waive_all_v6b=waive_all_v6b,
    )

    deadline = time.monotonic() + timeout_seconds
    timed_out = False
    results: list[PatchCandidateResult] = []

    for raw_patch in patches:
        patch_id = str(getattr(raw_patch, "patch_id", "<invalid>"))
        if time.monotonic() > deadline:
            timed_out = True
            results.append(
                PatchCandidateResult(
                    patch_id=patch_id,
                    status="SKIPPED_TIMEOUT",
                    reason=f"Patch simulation exceeded cooperative timeout ({timeout_seconds}s).",
                    score_before=baseline_score,
                )
            )
            continue

        try:
            patch = (
                raw_patch
                if isinstance(raw_patch, PatchCandidateInput)
                else PatchCandidateInput.model_validate(raw_patch)
            )
            patch_id = patch.patch_id
            if not patch.ops or len(patch.ops) > MAX_PATCH_SIMULATION_OPS_PER_PATCH:
                raise ValueError(
                    f"Patch '{patch.patch_id}' must contain 1.."
                    f"{MAX_PATCH_SIMULATION_OPS_PER_PATCH} Bucket-A operations."
                )
            cand_ver = verify_bucket_a_codemods(
                draft_ir,
                bucket_a_ops=patch.ops,
                verifier_ctx=base_ctx,
                locks=locks,
                prior_ir=prior_ir,
                modeling_preferences=prefs,
                persisted_waivers=persisted_waivers,
                active_decisions=active_modeling_decisions,
                apply_wave_delta=True,
            )
        except (ValueError, ValidationError, OpenDVError) as exc:
            results.append(
                PatchCandidateResult(
                    patch_id=patch_id,
                    status="REJECTED_INVALID_PARAMS",
                    reason=str(exc),
                    score_before=baseline_score,
                )
            )
            continue

        bres = cand_ver.bucket_result
        if bres is not None and (bres.requires_bucket_b or bres.rerouted_entities):
            esc_reasons = [q.title for q in bres.bucket_b_escalations]
            if bres.rerouted_entities:
                esc_reasons.append(
                    f"Companion reroute created: {', '.join(bres.rerouted_entities)}"
                )
            results.append(
                PatchCandidateResult(
                    patch_id=patch.patch_id,
                    status="ESCALATED_BUCKET_B",
                    reason="; ".join(esc_reasons) or "Patch escalated to Bucket B.",
                    score_before=baseline_score,
                )
            )
            continue

        cand_ir = cand_ver.certified_ir
        cand_sha = sha256_jcs(cand_ir.model_dump(mode="json"))
        if cand_sha == baseline_sha:
            results.append(
                PatchCandidateResult(
                    patch_id=patch.patch_id,
                    status="REJECTED_NOOP",
                    reason="Patch produced zero structural change to CertifiedVaultIR.",
                    score_before=baseline_score,
                )
            )
            continue

        cand_report = cand_ver.verifier_report
        assert cand_report is not None
        new_blocking = _unwaived_blocking_keys(
            cand_report,
            justifications=cand_ir.justifications,
            ontology_waivers=ontology_waivers,
            waive_all_v6b=waive_all_v6b,
        ) - base_blocking
        if cand_ver.non_waivable_decision_conflict or new_blocking:
            reasons: list[str] = []
            if cand_ver.non_waivable_decision_conflict:
                reasons.append("Non-waivable modeling decision conflict detected.")
            if new_blocking:
                rules_str = ", ".join(sorted({r for r, _ in new_blocking}))
                reasons.append(f"Introduced blocking symbolic gate failure(s): {rules_str}.")
            results.append(
                PatchCandidateResult(
                    patch_id=patch.patch_id,
                    status="REJECTED_SYMBOLIC_REGRESSION",
                    reason=" ".join(reasons),
                    score_before=baseline_score,
                    introduced_rule_ids=sorted({r for r, _ in new_blocking}),
                )
            )
            continue

        cand_justs = _effective_justifications(
            cand_report, persisted_waivers, waive_all_v6b=waive_all_v6b
        )
        cand_constraints, score_after = _score_ir_snapshot(
            cand_ir,
            cand_report,
            profiles=profiles,
            ontology=ontology,
            locks=locks,
            justifications=cand_justs,
            ontology_waivers=ontology_waivers,
            horizon_assumptions=horizon_assumptions,
            prover_report=None,
            v8_run_id=base_v8_run_id,
            v8_verdict=base_v8_verdict,
            v8_ir_sha256=base_v8_sha,
            wave_status=wave_status,
            v8_summary=None,
        )
        cand_active = _active_rule_entity_pairs(
            cand_constraints,
            cand_report,
            justifications=[*cand_ir.justifications, *cand_justs],
            ontology_waivers=ontology_waivers,
            waive_all_v6b=waive_all_v6b,
        )
        results.append(
            PatchCandidateResult(
                patch_id=patch.patch_id,
                status="APPLIED_VERIFIED",
                score_before=baseline_score,
                score_after=score_after,
                score_delta=round(score_after - baseline_score, 2),
                resolved_rule_ids=sorted({r for r, _ in (base_active - cand_active)}),
                introduced_rule_ids=sorted({r for r, _ in (cand_active - base_active)}),
            )
        )

    return PatchSimulationReport(
        status="TIMED_OUT" if timed_out else "READY",
        baseline_ir_sha256=baseline_sha,
        baseline_score=baseline_score,
        results=results,
    )


__all__ = [
    "DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS",
    "MAX_PATCH_SIMULATION_OPS_PER_PATCH",
    "MAX_PATCH_SIMULATION_PATCHES",
    "BucketAVerificationResult",
    "simulate_patch_plan",
    "verify_bucket_a_codemods",
]

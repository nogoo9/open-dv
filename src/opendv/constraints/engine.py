"""Layer-2 Vault Lock-In & Structural Constraints analysis entrypoint."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal

from opendv.constraints._catalog import (
    BLAST_RADIUS_TIERS,
    CONSTRAINT_DOMAINS,
    RULE_CATALOG,
)
from opendv.constraints.evo_guarantees import build_evo_guarantees, get_evo_catalog
from opendv.constraints.horizon_v8 import evaluate_horizon_v8
from opendv.constraints.hub_rules import evaluate_hub_rules
from opendv.constraints.link_rules import evaluate_link_rules
from opendv.constraints.sat_rules import evaluate_sat_rules
from opendv.constraints.type_rules import evaluate_type_rules
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import (
    ConstraintFinding,
    ConstraintsReport,
    ConstraintsSpecResp,
)
from opendv.models.diagnostics import (
    AntiPatternJustification,
    BlastRadiusTier,
    ConstraintSeverity,
    HorizonCriticVerdict,
    VerifierDiagnostic,
)
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import (
    DefectFamily,
    InputCoverage,
    build_vault_signal_index,
    is_diagnostic_waived,
)

_SEVERITY_RANK: Final[dict[ConstraintSeverity, int]] = {
    "BLOCKER": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
    "INFO": 4,
}
_BRK_FAMILIES: Final[dict[str, tuple[DefectFamily, ...]]] = {
    "BRK-01": ("HUB_KEY_TIER", "DEMOTED_NATURAL_KEY", "WEAK_DEPENDENT_HUB"),
    "BRK-02": ("LINK_ARITY", "TRANSACTIONAL_LINK_MUTABILITY", "OPTIONAL_LINK_ZERO_KEY_RISK"),
    "BRK-02B": ("OPTIONAL_LINK_ZERO_KEY_RISK",),
    "BRK-03": ("SINGLE_ACTIVE_SAT",),
    "BRK-04": ("SINGLE_ACTIVE_SAT",),
    "BRK-05": ("HUB_KEY_TIER",),
    "BRK-06": (
        "FAT_OR_MIXED_VELOCITY_SAT",
        "QUERY_FANOUT_NO_PIT",
        "NUMERIC_PRECISION",
        "CLOSED_ENUM",
    ),
    "BRK-07": ("BITEMPORAL_GAP", "SAL_TEMPORAL_GAP", "TRANSACTIONAL_LINK_MUTABILITY"),
}
_COVERAGE_WEIGHTS: Final[tuple[tuple[str, float], ...]] = (
    ("profiles", 0.30),
    ("ontology", 0.30),
    ("symbolic_verifier", 0.25),
    ("v6_prover", 0.10),
    ("v8_horizon", 0.05),
)


def _compute_input_coverage(
    *,
    has_profiles: bool,
    has_ontology: bool,
    has_symbolic_verifier: bool,
    has_matched_v6_prover: bool,
    has_matched_v8_horizon: bool,
) -> InputCoverage:
    present = {
        "profiles": has_profiles,
        "ontology": has_ontology,
        "symbolic_verifier": has_symbolic_verifier,
        "v6_prover": has_matched_v6_prover,
        "v8_horizon": has_matched_v8_horizon,
    }
    ratio = round(sum(w for name, w in _COVERAGE_WEIGHTS if present[name]), 2)
    return InputCoverage(
        ratio=ratio,
        has_profiles=has_profiles,
        has_ontology=has_ontology,
        has_symbolic_verifier=has_symbolic_verifier,
        has_matched_v6_prover=has_matched_v6_prover,
        has_matched_v8_horizon=has_matched_v8_horizon,
        missing_inputs=[name for name, _ in _COVERAGE_WEIGHTS if not present[name]],
    )


def _find_matching_waiver_id(
    diag: VerifierDiagnostic,
    justifications: Sequence[AntiPatternJustification],
) -> str | None:
    for just in justifications:
        if (just.actor == "human" or just.reviewed_by_v7) and (
            (just.rule_id == diag.rule_id and just.entity_name == diag.entity_name)
            or (
                diag.suggested_waiver_id is not None
                and just.waiver_id == diag.suggested_waiver_id
            )
        ):
            return just.waiver_id
    return None


def _apply_governance(
    findings: Sequence[ConstraintFinding],
    *,
    justifications: Sequence[AntiPatternJustification],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    verifier_diagnostics: Sequence[VerifierDiagnostic],
) -> list[ConstraintFinding]:
    vdiag_by_rule_entity = {(d.rule_id, d.entity_name): d for d in verifier_diagnostics}
    accepted_assumptions = [
        ha
        for ha in horizon_assumptions
        if ha.steward_decision == "ACCEPT" and ha.assumption_id != "ha-hq-v8-low-score"
    ]

    governed: list[ConstraintFinding] = []
    for finding in findings:
        if finding.kind != "RISK":
            governed.append(finding)
            continue

        waived_id: str | None = None
        for cand_rule in (finding.rule_id, *finding.related_verifier_rule_ids):
            diag = vdiag_by_rule_entity.get((cand_rule, finding.entity_name)) or VerifierDiagnostic(
                gate="V6b",
                rule_id=cand_rule,
                severity="WARN",
                entity_name=finding.entity_name,
                concept_uri=finding.concept_uri,
                waivable=True,
                message=finding.summary,
            )
            if is_diagnostic_waived(diag, justifications=justifications):
                waived_id = _find_matching_waiver_id(diag, justifications)
                break

        if waived_id is not None:
            governed.append(
                finding.model_copy(
                    update={"governance_status": "WAIVED", "waiver_id": waived_id}
                )
            )
            continue

        brk_matches = [
            ha
            for ha in accepted_assumptions
            if finding.defect_family
            in _BRK_FAMILIES.get(ha.brk_code.strip().upper(), ())
        ]
        matched_ha = next(
            (
                ha
                for ha in brk_matches
                if ha.entity_names and finding.entity_name in ha.entity_names
            ),
            None,
        ) or next((ha for ha in brk_matches if not ha.entity_names), None)
        if matched_ha is not None:
            scope_tag: Literal["entity_scoped", "legacy_brk_scope"] = (
                "entity_scoped" if matched_ha.entity_names else "legacy_brk_scope"
            )
            governed.append(
                finding.model_copy(
                    update={
                        "governance_status": "ACCEPTED",
                        "assumption_id": matched_ha.assumption_id,
                        "assumption_scope_tag": scope_tag,
                    }
                )
            )
            continue

        governed.append(finding)
    return governed


def analyze_constraints(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile] = (),
    *,
    ontology: GraphAOntology | None = None,
    locks: EvolutionLockSpec | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    v8_run_id: str | None = None,
    v8_verdict: HorizonCriticVerdict | None = None,
    v8_ir_sha256: str | None = None,
    wave_status: Literal["OPEN", "SEALED"] = "OPEN",
    verifier_diagnostics: Sequence[VerifierDiagnostic] = (),
    has_symbolic_verifier: bool = False,
    prover_matched_sha: bool = False,
) -> ConstraintsReport:
    """Evaluate all 13 deterministic CON-* rules, EVO-01..08, and V8 Horizon state."""
    ir_sha256 = sha256_jcs(ir.model_dump(mode="json"))
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)

    raw_findings: list[ConstraintFinding] = [
        *evaluate_hub_rules(ir, signal_index),
        *evaluate_link_rules(ir, signal_index),
        *evaluate_sat_rules(ir, signal_index),
        *evaluate_type_rules(ir, signal_index),
    ]
    merged_justs = [*ir.justifications, *justifications]
    governed = _apply_governance(
        raw_findings,
        justifications=merged_justs,
        horizon_assumptions=horizon_assumptions,
        verifier_diagnostics=verifier_diagnostics,
    )
    ordered = sorted(
        governed,
        key=lambda f: (
            0 if f.kind == "RISK" else 1,
            _SEVERITY_RANK[f.severity],
            f.rule_id,
            f.entity_name,
            f.attribute_name or "",
            f.finding_id,
        ),
    )

    by_blast_radius: dict[BlastRadiusTier, int] = {tier: 0 for tier in BLAST_RADIUS_TIERS}
    risk_count = 0
    commitment_count = 0
    for f in ordered:
        if f.kind == "RISK":
            risk_count += 1
            by_blast_radius[f.blast_radius] += 1
        else:
            commitment_count += 1

    horizon_summary = evaluate_horizon_v8(
        ir,
        v8_run_id=v8_run_id,
        v8_verdict=v8_verdict,
        v8_ir_sha256=v8_ir_sha256,
        wave_status=wave_status,
        ir_sha256=ir_sha256,
    )
    has_profiles = bool(signal_index.table_profiles) or any(p.tables for p in profiles)
    has_matched_v8 = (
        horizon_summary.status in ("AVAILABLE", "LOCKED_SEALED")
        and horizon_summary.verdict is not None
    )
    coverage = _compute_input_coverage(
        has_profiles=has_profiles,
        has_ontology=ontology is not None,
        has_symbolic_verifier=has_symbolic_verifier
        or any(d.gate != "V6" for d in verifier_diagnostics),
        has_matched_v6_prover=prover_matched_sha,
        has_matched_v8_horizon=has_matched_v8,
    )

    return ConstraintsReport(
        ir_sha256=ir_sha256,
        wave_number=ir.wave_number,
        input_coverage=coverage,
        risk_count=risk_count,
        commitment_count=commitment_count,
        by_blast_radius=by_blast_radius,
        findings=ordered,
        evo_guarantees=build_evo_guarantees(ir),
        horizon_summary=horizon_summary,
    )


def get_constraints_spec() -> ConstraintsSpecResp:
    """Return static catalog specification for CON-* rules, domains, and EVO-01..08."""
    rules = [
        {
            "rule_id": meta.rule_id,
            "domain": meta.domain,
            "defect_family": meta.defect_family,
            "blast_radius": meta.blast_radius,
            "severity": meta.severity,
            "summary": meta.summary,
        }
        for meta in RULE_CATALOG.values()
    ]
    return ConstraintsSpecResp(
        domains=list(CONSTRAINT_DOMAINS),
        rules=rules,
        evo_catalog=get_evo_catalog(),
    )

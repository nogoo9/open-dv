"""Deterministic Gate V6b agent waiver firewall and V7 justification auditing."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from opendv.modeling._interrupt_policy import _build_ir_scope_maps
from opendv.modeling._mmad_critics import anonymize_critic_payload
from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import (
    CEGAR_POLICY_SPECS,
    VALID_V6B_RULE_IDS,
    CegarPolicy,
    compute_cegar_energy,
    compute_deterministic_energy,
)
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import SemanticCriticVerdict
from opendv.verifier.ports import VerifierContext, VerifierReport
from opendv.verifier.v6b_antipatterns import (
    evaluate_v6b_accounting,
    is_diagnostic_waived,
    resolve_effective_v6b_blocking_rules,
)

MIN_AGENT_WAIVER_NON_WS_CHARS: Final[int] = 30
MIN_AGENT_WAIVER_DISTINCT_WORDS: Final[int] = 4

_ALNUM_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def _matching_diagnostics(
    just: AntiPatternJustification,
    report: VerifierReport | None,
) -> list[VerifierDiagnostic]:
    if report is None:
        return []
    matched: list[VerifierDiagnostic] = []
    seen_ids: set[int] = set()
    for diag in (*report.v6b_diagnostics, *report.all_diagnostics):
        if id(diag) in seen_ids:
            continue
        seen_ids.add(id(diag))
        if (diag.rule_id == just.rule_id and diag.entity_name == just.entity_name) or (
            diag.suggested_waiver_id is not None and diag.suggested_waiver_id == just.waiver_id
        ):
            matched.append(diag)
    return matched


def evaluate_agent_waiver_firewall(
    just: AntiPatternJustification,
    *,
    ir: CertifiedVaultIR,
    report: VerifierReport | None = None,
    ontology: GraphAOntology | None = None,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> str | None:
    """Return deterministic rejection reason if an agent V6b waiver violates firewall rules."""
    if just.actor != "agent":
        return None

    matched_diags = _matching_diagnostics(just, report)
    if just.rule_id not in VALID_V6B_RULE_IDS or any(d.waivable is False for d in matched_diags):
        return (
            f"Rule '{just.rule_id}' on '{just.entity_name}' is non-waivable and cannot be "
            "self-waived by an agent."
        )

    if just.rule_id == "DV-AP-009":
        return (
            "Agent waivers cannot waive unisolated PII (DV-AP-009); isolate PII in "
            "sat_*_pii or request a human Steward waiver."
        )

    conflict_ids: list[str] = [
        did for d in matched_diags for did in d.conflicting_decision_ids if did
    ]
    scoped_decs = [
        d
        for d in active_decisions
        if d.status == "ACTIVE" and (d.scope_entities or d.scope_tables or d.scope_concepts)
    ]
    if scoped_decs:
        ent_tables, ent_concepts, uri_to_name = _build_ir_scope_maps(ir, ontology)
        ent_cf = just.entity_name.strip().casefold()
        j_ents = {ent_cf} if ent_cf else set()
        j_tbls = ent_tables.get(ent_cf, set())
        j_cons = set(ent_concepts.get(ent_cf, set()))
        for diag in matched_diags:
            if diag.concept_uri and diag.concept_uri in uri_to_name:
                j_cons.add(uri_to_name[diag.concept_uri].strip().casefold())
        for dec in scoped_decs:
            se = {x.strip().casefold() for x in dec.scope_entities if x.strip()}
            st = {x.strip().casefold() for x in dec.scope_tables if x.strip()}
            sc = {x.strip().casefold() for x in dec.scope_concepts if x.strip()}
            if (j_ents & se) or (j_tbls & st) or (j_cons & sc):
                conflict_ids.append(dec.decision_id)

    unique_conflicts = list(dict.fromkeys(conflict_ids))
    if unique_conflicts:
        return (
            f"Agent waiver '{just.waiver_id}' conflicts with active Steward decision(s): "
            f"{', '.join(unique_conflicts)}."
        )

    non_ws_len = len("".join(just.rationale.split()))
    distinct_words = {w.casefold() for w in _ALNUM_WORD_RE.findall(just.rationale)}
    if (
        non_ws_len < MIN_AGENT_WAIVER_NON_WS_CHARS
        or len(distinct_words) < MIN_AGENT_WAIVER_DISTINCT_WORDS
    ):
        return (
            f"Agent waiver rationale is too short or evasive ({non_ws_len} non-whitespace chars, "
            f"{len(distinct_words)} distinct words; minimum {MIN_AGENT_WAIVER_NON_WS_CHARS} chars "
            f"and {MIN_AGENT_WAIVER_DISTINCT_WORDS} distinct words)."
        )
    return None


def audit_v6b_justifications(
    ir: CertifiedVaultIR,
    verdict: SemanticCriticVerdict,
    *,
    report: VerifierReport | None = None,
    ontology: GraphAOntology | None = None,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> tuple[CertifiedVaultIR, list[str]]:
    """Audit V6b waivers against V7 verdict + deterministic firewall, mutating verdict in-place."""
    merged_rejected = {
        wid: anonymize_critic_payload(reason)
        for wid, reason in verdict.rejected_waivers.items()
    }
    for just in ir.justifications:
        reason = evaluate_agent_waiver_firewall(
            just,
            ir=ir,
            report=report,
            ontology=ontology,
            active_decisions=active_decisions,
        )
        if reason is not None:
            merged_rejected[just.waiver_id] = anonymize_critic_payload(reason)

    rejected_ids = set(merged_rejected)
    cleaned_accepted = [wid for wid in verdict.accepted_waiver_ids if wid not in rejected_ids]
    verdict.accepted_waiver_ids[:] = cleaned_accepted
    verdict.rejected_waivers.clear()
    verdict.rejected_waivers.update(merged_rejected)

    accepted_set = set(cleaned_accepted)
    updated_justs: list[AntiPatternJustification] = []
    marked_ids: list[str] = []
    changed = False
    for just in ir.justifications:
        if just.waiver_id in accepted_set:
            if not just.reviewed_by_v7:
                changed = True
                updated_justs.append(just.model_copy(update={"reviewed_by_v7": True}))
            else:
                updated_justs.append(just)
            marked_ids.append(just.waiver_id)
        elif just.actor == "agent" and just.reviewed_by_v7:
            changed = True
            updated_justs.append(just.model_copy(update={"reviewed_by_v7": False}))
        else:
            updated_justs.append(just)

    if not changed:
        return ir, marked_ids
    return ir.model_copy(update={"justifications": updated_justs}), marked_ids


def finalize_v6b_report_and_draft(
    *,
    draft_l1: DraftVaultIR,
    cert_ir: CertifiedVaultIR,
    v7_verdict: SemanticCriticVerdict,
    report: VerifierReport,
    base_ctx: VerifierContext,
    ontology: GraphAOntology | None,
    policy: CegarPolicy,
    modeling_preferences: ModelingPreferences,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> tuple[DraftVaultIR, CertifiedVaultIR, VerifierReport, int]:
    """Audit V6b waivers, sync draft_l1 flags, and recompute energy/report."""
    cert_ir, _ = audit_v6b_justifications(
        cert_ir,
        v7_verdict,
        report=report,
        ontology=ontology,
        active_decisions=active_decisions,
    )
    flag_by_id = {j.waiver_id: j.reviewed_by_v7 for j in cert_ir.justifications}
    if any(
        j.waiver_id in flag_by_id and j.reviewed_by_v7 != flag_by_id[j.waiver_id]
        for j in draft_l1.justifications
    ):
        draft_l1 = draft_l1.model_copy(
            update={
                "justifications": [
                    j.model_copy(update={"reviewed_by_v7": flag_by_id[j.waiver_id]})
                    if j.waiver_id in flag_by_id and j.reviewed_by_v7 != flag_by_id[j.waiver_id]
                    else j
                    for j in draft_l1.justifications
                ]
            }
        )
    v6b_fail, waived_cnt, adv_cnt = evaluate_v6b_accounting(
        report.v6b_diagnostics,
        justifications=cert_ir.justifications,
        ontology_waivers=base_ctx.ontology_waivers,
    )
    pspec = CEGAR_POLICY_SPECS[policy]
    eff_blocking = resolve_effective_v6b_blocking_rules(policy, modeling_preferences)
    blocking_v6b_fail = len(
        {
            (d.rule_id, d.entity_name)
            for d in report.v6b_diagnostics
            if (d.rule_id in eff_blocking or pspec.require_zero_unwaived_v6b)
            and d.severity != "ADVISORY"
            and not is_diagnostic_waived(
                d,
                justifications=cert_ir.justifications,
                ontology_waivers=base_ctx.ontology_waivers,
            )
        }
    )
    det_energy = compute_deterministic_energy(report.v1_v6_fail_count, blocking_v6b_fail)
    energy_e = compute_cegar_energy(
        report.v1_v6_fail_count, v6b_fail, policy=policy, v7_score=v7_verdict.score
    )
    upd_report = report.model_copy(
        update={
            "v6b_fail_count": v6b_fail,
            "waived_v6b_count": waived_cnt,
            "advisory_count": adv_cnt,
            "energy_e": energy_e,
            "deterministic_energy": det_energy,
            "passed": (
                report.v1_v6_fail_count == 0
                and det_energy == 0
                and not (pspec.require_zero_unwaived_v6b and v6b_fail > 0)
            ),
        }
    )
    return draft_l1, cert_ir, upd_report, energy_e


__all__ = [
    "MIN_AGENT_WAIVER_DISTINCT_WORDS",
    "MIN_AGENT_WAIVER_NON_WS_CHARS",
    "audit_v6b_justifications",
    "evaluate_agent_waiver_firewall",
    "finalize_v6b_report_and_draft",
]

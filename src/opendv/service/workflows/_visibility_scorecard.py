"""Layer 4 Rule Scorecard (V1-V6b) Read Model with live symbolic checks & V6 runtime state."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.models.conformance import ProofScopeEnum
from opendv.models.diagnostics import IRProverReport, VerifierDiagnostic
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.wire_dtos_visibility import (
    ScorecardCheckRow,
    ScorecardGateId,
    ScorecardStatus,
    VaultScorecardResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.workflows._vault_analysis_context import load_vault_analysis_context
from opendv.service.workflows._visibility_freshness import build_page_meta
from opendv.verifier import run_v1_to_v6_gates

_V1_V5_RULE_CATALOG: tuple[tuple[ScorecardGateId, str, str], ...] = (
    *[
        ("V1", f"DV-STR-{i:03d}", f"Structural Vault invariant DV-STR-{i:03d}")
        for i in range(1, 18)
    ],
    ("V1", "DV-STR-018", "Forward ontology concept & hierarchy Hub realization"),
    ("V1", "DV-STR-019", "Forward ontology relationship, role & payload Link realization"),
    ("V1", "DV-STR-020", "Forward ontology bound enumeration RefTable realization"),
    ("V1", "DV-STR-021", "Forward Graph A PII & PII_ISOLATION non-exposure"),
    ("V1", "DV-STR-022", "Forward key_authority_tier & bkcc_default fidelity"),
    ("V1", "DV-STR-023", "Forward temporal_role & user_excluded fidelity"),
    ("V1", "DV-COL-001", "Source column uniqueness & type soundness"),
    ("V1", "DV-COL-002", "System metadata column integrity"),
    ("V1", "DV-CONF-002", "Unmerged shared Enterprise Hub must use TIER_3_LOCAL_SCOPED"),
    ("V1", "DV-CONF-003", "Cross-project raw Satellite mount forbidden; require vw_port_*"),
    ("V2", "DV-COL-003", "Hash key & BKCC determinism"),
    ("V2", "DV-COL-004", "Hash-diff recipe canonical ordering"),
    ("V2", "DV-COL-005", "BKCC collision scope policy compliance"),
    ("V2", "DV-COL-006", "Hub surrogate/natural key tier enforcement"),
    ("V2", "DV-COL-007", "Satellite hash_diff case-preserving normalization"),
    ("V2", "DV-COL-008", "Link participant hash recipe completeness"),
    ("V2", "DV-COL-009", "Staging hash recipe & raw pass-through alignment"),
    ("V2", "DV-COL-010", "Reference table key determinism"),
    ("V3", "DV-COL-011", "Zero-key & ghost-record sentinel integrity"),
    ("V3", "DV-COL-012", "Bridge & PIT temporal snapshot alignment"),
    ("V3", "DV-COL-013", "Satellite bitemporal & load_dts coverage"),
    ("V4", "REDACTED_PLACEHOLDER_LEAK", "Zero redacted placeholder leak in unstructured citations"),
    ("V5", "DV-EVO-001", "Hub business key immutability lock"),
    ("V5", "DV-EVO-002", "Link participant composition lock"),
    ("V5", "DV-EVO-003", "Physical alias backward-compatibility lock"),
    ("V5", "DV-EVO-004", "Evolution additive-only satellite guarantee"),
    ("V5", "DV-EVO-006", "Sealed source column append-only guarantee"),
    ("V5", "DV-EVO-007", "Hash-diff backwards-compatibility check"),
    ("V5", "DV-EVO-008", "PIT/Bridge rebuild determinism"),
    ("V5", "DV-CONF-001", "Enterprise Hub grain, BKCC, and hash recipe conformance"),
    ("V5", "DV-CONF-004", "Mounted contract epoch monotonicity and port compatibility"),
)

_V6B_RULE_TITLES: tuple[str, ...] = (
    *(f"ONT-AP-00{i}" for i in range(1, 6)),
    *(f"DV-AP-{i:03d}" for i in range(1, 11)),
    "DV-AP-012",
)

_WAIVABLE_V1_RULES: frozenset[str] = frozenset(
    {"DV-STR-018", "DV-STR-019", "DV-STR-020", "DV-STR-022"}
)


def _union_conflicts(diags: Sequence[VerifierDiagnostic]) -> list[str]:
    return sorted({did for d in diags for did in d.conflicting_decision_ids})


def _compute_proof_scope_summary(
    prover_rep: IRProverReport | None,
) -> tuple[ProofScopeEnum, int, int, int, dict[str, int]]:
    proved = carried = deferred = 0
    counts: dict[str, int] = {}
    has_deferred_z3 = False
    if prover_rep is not None:
        if prover_rep.cq_proof_statuses:
            for st in prover_rep.cq_proof_statuses.values():
                counts[st] = counts.get(st, 0) + 1
                if st == "PASSED":
                    proved += 1
                elif st == "CARRIED_FORWARD_CLEAN":
                    carried += 1
                elif st == "DEFERRED_TO_ESTATE_SQL_PACK":
                    deferred += 1
        elif prover_rep.cq_proof_results:
            for ok in prover_rep.cq_proof_results.values():
                st_key = "PASSED" if ok else "FAILED"
                counts[st_key] = counts.get(st_key, 0) + 1
                if ok:
                    proved += 1
        has_deferred_z3 = any(
            "deferred to step-7 estate sql pack" in d.message.lower()
            for d in prover_rep.ast_violations
        )
    if deferred > 0 or has_deferred_z3:
        scope: ProofScopeEnum = "ESTATE_WAREHOUSE_PUSHDOWN"
    elif carried > 0:
        scope = "DELTA_SUBGRAPH"
    else:
        scope = "FULL_LOCAL"
    return scope, proved, carried, deferred, counts


def get_vault_scorecard(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    wave_id: str | None = None,
    status: str | None = None,
    gate: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> VaultScorecardResp:
    """Evaluate symbolic V1-V5/V6b checks + wave-matched V6 runtime invariants."""
    analysis_ctx = load_vault_analysis_context(
        project_service,
        runtime_store,
        project_id,
        wave_id=wave_id,
        limit=limit,
        offset=offset,
        include_docs=True,
    )
    ir = analysis_ctx.ir
    eff_limit, eff_offset = analysis_ctx.limit, analysis_ctx.offset
    freshness = analysis_ctx.freshness
    ctx = analysis_ctx.verifier_ctx
    active_decisions = analysis_ctx.active_decisions
    report = run_v1_to_v6_gates(ir, ctx, prover=None, include_v6b=True)
    attach_conflicting_decision_ids(
        report, ir, ontology=ctx.ontology, active_decisions=active_decisions
    )
    waiver_by_rule: dict[tuple[str, str], str] = {}
    v1b_waiver_by_rule: dict[str, list[str]] = {}
    for w in [*ir.justifications, *ctx.persisted_waivers]:
        waiver_by_rule[(w.rule_id, w.entity_name)] = w.waiver_id
        waiver_by_rule.setdefault((w.rule_id, "*"), w.waiver_id)
        if (w.actor == "human" or w.reviewed_by_v7) and w.waiver_id not in (
            wids := v1b_waiver_by_rule.setdefault(w.rule_id, [])
        ):
            wids.append(w.waiver_id)
    for ow in ctx.ontology_waivers:
        waiver_by_rule[(ow.rule_id, ow.concept_uri)] = ow.waiver_id
        if ow.waiver_id not in (wids := v1b_waiver_by_rule.setdefault(ow.rule_id, [])):
            wids.append(ow.waiver_id)

    diags_by_rule: dict[str, list[VerifierDiagnostic]] = {}
    for d in report.all_diagnostics:
        diags_by_rule.setdefault(d.rule_id, []).append(d)

    disabled_v6b = (
        set((ctx.modeling_preferences or ModelingPreferences()).disabled_v6b_blocks)
        if ctx.policy != "strict"
        else set()
    )
    rows: list[ScorecardCheckRow] = []

    for g_id, r_id, title in _V1_V5_RULE_CATALOG:
        matched = diags_by_rule.get(r_id, [])
        is_waivable = r_id in _WAIVABLE_V1_RULES
        if matched:
            first = matched[0]
            rows.append(
                ScorecardCheckRow(
                    gate=g_id,
                    rule_id=r_id,
                    title=title,
                    severity="BLOCKER" if first.severity in ("BLOCKER", "ERROR") else "WARNING",
                    status="FAIL",
                    source_layer="project_sqlite",
                    waivable=is_waivable,
                    entity_refs=sorted({m.entity_name for m in matched}),
                    plain_reason=first.message,
                    conflicting_decision_ids=_union_conflicts(matched),
                )
            )
        elif is_waivable and (v1_wids := v1b_waiver_by_rule.get(r_id)):
            rows.append(
                ScorecardCheckRow(
                    gate=g_id,
                    rule_id=r_id,
                    title=title,
                    severity="INFO",
                    status="WAIVED",
                    source_layer="project_sqlite",
                    waivable=True,
                    waiver_id=v1_wids[0],
                    plain_reason=f"Waived for Wave {ir.wave_number} ({', '.join(v1_wids)}).",
                )
            )
        else:
            rows.append(
                ScorecardCheckRow(
                    gate=g_id,
                    rule_id=r_id,
                    title=title,
                    severity="INFO",
                    status="PASS",
                    source_layer="project_sqlite",
                    waivable=is_waivable,
                    plain_reason=f"Verified cleanly for Wave {ir.wave_number}.",
                )
            )

    for ap_id in _V6B_RULE_TITLES:
        matched = diags_by_rule.get(ap_id, [])
        if ap_id in disabled_v6b:
            row_st: ScorecardStatus = "DISABLED_BY_USER"
            sev: Literal["BLOCKER", "WARNING", "INFO"] = "INFO"
            reason = "Disabled in project Modeling Strategy preferences."
            wid: str | None = None
            refs: list[str] = []
            conflicts: list[str] = []
        elif matched:
            first = matched[0]
            wid = waiver_by_rule.get((ap_id, first.entity_name)) or waiver_by_rule.get((ap_id, "*"))
            row_st = "WAIVED" if wid else ("ADVISORY" if first.severity == "ADVISORY" else "FAIL")
            sev = (
                "INFO"
                if wid
                else ("WARNING" if first.severity in ("WARN", "ADVISORY") else "BLOCKER")
            )
            reason = f"{first.message} ({wid})." if wid else first.message
            refs = sorted({m.entity_name for m in matched})
            conflicts = _union_conflicts(matched)
        else:
            wid = waiver_by_rule.get((ap_id, "*"))
            row_st = "WAIVED" if wid else "PASS"
            sev = "INFO"
            reason = (
                f"Waived for Wave {ir.wave_number} ({wid})."
                if wid
                else f"No {ap_id} anti-pattern detected."
            )
            refs = []
            conflicts = []
        rows.append(
            ScorecardCheckRow(
                gate="V6b",
                rule_id=ap_id,
                title=f"Anti-pattern rule {ap_id}",
                severity=sev,
                status=row_st,
                source_layer="project_sqlite",
                waivable=True,
                waiver_id=wid,
                entity_refs=refs,
                plain_reason=reason,
                conflicting_decision_ids=conflicts,
            )
        )

    v6_report = analysis_ctx.v6_report
    if v6_report is not None:
        v6_report = v6_report.model_copy(deep=True)
        attach_conflicting_decision_ids(
            v6_report, ir, ontology=ctx.ontology, active_decisions=active_decisions
        )
    prover_rep: IRProverReport | None = v6_report.prover_report if v6_report else None
    v6_diags_by_rule: dict[str, list[VerifierDiagnostic]] = {}
    if v6_report is not None:
        for d in v6_report.all_diagnostics:
            v6_diags_by_rule.setdefault(d.rule_id, []).append(d)

    for i in range(1, 16):
        dyn_id = f"DV-DYN-{i:03d}"
        if prover_rep is not None and dyn_id in prover_rep.dyn_results:
            ok = prover_rep.dyn_results[dyn_id]
            d_list = v6_diags_by_rule.get(dyn_id, [])
            rows.append(
                ScorecardCheckRow(
                    gate="V6",
                    rule_id=dyn_id,
                    title=f"Dynamic runtime invariant {dyn_id}",
                    severity="INFO" if ok else "BLOCKER",
                    status="PASS" if ok else "FAIL",
                    source_layer="runtime_sqlite",
                    waivable=False,
                    entity_refs=sorted({d.entity_name for d in d_list}),
                    plain_reason=(
                        d_list[0].message if d_list else f"Verified in :memory: DuckDB ({dyn_id})."
                    ),
                    conflicting_decision_ids=[] if ok else _union_conflicts(d_list),
                )
            )
        else:
            rows.append(
                ScorecardCheckRow(
                    gate="V6",
                    rule_id=dyn_id,
                    title=f"Dynamic runtime invariant {dyn_id}",
                    severity="INFO",
                    status="SKIPPED",
                    source_layer="runtime_sqlite",
                    waivable=False,
                    plain_reason=(
                        "Runtime proof absent (imported or unverified); "
                        "click Re-Verify (V6) to run."
                    ),
                )
            )

    ap11_diags = v6_diags_by_rule.get("DV-AP-011", [])
    if "DV-AP-011" in disabled_v6b:
        ap11_st: ScorecardStatus = "DISABLED_BY_USER"
        ap11_msg = "Disabled in project Modeling Strategy preferences."
        ap11_wid: str | None = None
    elif prover_rep is None:
        ap11_st = "SKIPPED"
        ap11_msg = "Runtime Batch-3 probe absent; click Re-Verify (V6) to evaluate."
        ap11_wid = None
    elif ap11_diags:
        ap11_wid = waiver_by_rule.get(
            ("DV-AP-011", ap11_diags[0].entity_name)
        ) or waiver_by_rule.get(("DV-AP-011", "*"))
        ap11_st = (
            "WAIVED"
            if ap11_wid
            else ("ADVISORY" if ap11_diags[0].severity == "ADVISORY" else "FAIL")
        )
        ap11_msg = ap11_diags[0].message
    else:
        ap11_st = "PASS"
        ap11_msg = "No technical-churn attribute isolated failure detected."
        ap11_wid = None
    ap11_conflicts = (
        _union_conflicts(ap11_diags) if ap11_st in ("FAIL", "WAIVED", "ADVISORY") else []
    )
    rows.append(
        ScorecardCheckRow(
            gate="V6",
            rule_id="DV-AP-011",
            title="Runtime Batch-3 technical-churn probe DV-AP-011",
            severity="WARNING" if ap11_st == "FAIL" else "INFO",
            status=ap11_st,
            source_layer="runtime_sqlite",
            waivable=True,
            waiver_id=ap11_wid,
            entity_refs=sorted({d.entity_name for d in ap11_diags}),
            plain_reason=ap11_msg,
            conflicting_decision_ids=ap11_conflicts,
        )
    )

    summary_counts: dict[str, int] = {}
    facets: dict[str, dict[str, int]] = {"status": {}, "gate": {}}
    q_clean = (q or "").strip().lower()
    filtered: list[ScorecardCheckRow] = []
    for row in rows:
        summary_counts[row.status] = summary_counts.get(row.status, 0) + 1
        facets["status"][row.status] = facets["status"].get(row.status, 0) + 1
        facets["gate"][row.gate] = facets["gate"].get(row.gate, 0) + 1
        if status and row.status != status.upper():
            continue
        if gate and row.gate.lower() != gate.lower():
            continue
        if (
            q_clean
            and q_clean not in row.rule_id.lower()
            and q_clean not in row.title.lower()
            and q_clean not in row.plain_reason.lower()
        ):
            continue
        filtered.append(row)

    page_meta, sliced = build_page_meta(filtered, limit=eff_limit, offset=eff_offset, facets=facets)
    proof_scope, proved_cq, carried_cq, deferred_cq, cq_counts = _compute_proof_scope_summary(
        prover_rep
    )
    return VaultScorecardResp(
        freshness=freshness,
        page=page_meta,
        checks=sliced,
        summary_counts=summary_counts,
        proof_scope=proof_scope,
        proved_cq_count=proved_cq,
        carried_forward_cq_count=carried_cq,
        deferred_estate_cq_count=deferred_cq,
        cq_coverage_counts=cq_counts,
    )

"""Layer 4 Rule Scorecard (V1-V6b) Read Model with live symbolic checks & V6 runtime state."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.models.diagnostics import AntiPatternJustification, IRProverReport, VerifierDiagnostic
from opendv.models.events import OcrPageReceipt
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import DocumentMap
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_visibility import (
    ScorecardCheckRow,
    ScorecardGateId,
    ScorecardStatus,
    VaultScorecardResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.workflows._run_adapters import list_project_runs
from opendv.service.workflows._vault_decisions import load_effective_active_decisions
from opendv.service.workflows._vault_revisions import (
    load_cegar_result,
    resolve_evolution_lock_for_wave,
)
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    prepare_vault_read_context,
)
from opendv.verifier import VerifierContext, VerifierReport, run_v1_to_v6_gates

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
)

_V6B_RULE_TITLES: tuple[str, ...] = (
    *(f"ONT-AP-00{i}" for i in range(1, 6)),
    *(f"DV-AP-{i:03d}" for i in range(1, 11)),
    "DV-AP-012",
)

_WAIVABLE_V1_RULES: frozenset[str] = frozenset(
    {"DV-STR-018", "DV-STR-019", "DV-STR-020", "DV-STR-022"}
)


def _load_lightweight_context(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None,
) -> VerifierContext:
    """Build lightweight VerifierContext skipping MinHash clustering & DuckDB sample I/O."""
    view = project_service.get_project_view(project_id)
    ont: GraphAOntology | None = None
    if view.active_ontology_rev_id:
        env = project_service.get_artifact(
            project_id, revision_id=view.active_ontology_rev_id, include_payload=True
        )
        if isinstance(env.payload, dict):
            ont = GraphAOntology.model_validate(env.payload)
    _, loaded_profiles = load_source_profiles_for_wave(project_service, project_id, wave_id=wave_id)
    profiles = [p for p in loaded_profiles if p.tables]
    doc_maps = [
        DocumentMap.model_validate(a.payload)
        for a in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.DOCUMENT_MAP,
            is_active_only=True,
            include_payload=True,
        )
        if isinstance(a.payload, dict)
    ]
    ocr_receipts = [
        OcrPageReceipt.model_validate(a.payload)
        for a in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.OCR_RECEIPT,
            is_active_only=False,
            include_payload=True,
        )
        if isinstance(a.payload, dict)
    ]
    persisted_waivers = [
        AntiPatternJustification.model_validate(a.payload)
        for a in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.VAULT_WAIVER,
            is_active_only=True,
            include_payload=True,
        )
        if isinstance(a.payload, dict) and (wave_id is None or a.wave_id in (wave_id, None))
    ]
    ont_waivers = [
        OntologyWaiverSpec.model_validate(a.payload)
        for a in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.ONTOLOGY_WAIVER,
            is_active_only=True,
            include_payload=True,
        )
        if isinstance(a.payload, dict)
    ]
    locks: EvolutionLockSpec | None = None
    if wave_id:
        locks = resolve_evolution_lock_for_wave(project_service, project_id, wave_id, None)
    active_decisions = load_effective_active_decisions(project_service, project_id, wave_id=wave_id)
    return VerifierContext(
        profiles=profiles,
        ontology=ont,
        evolution_locks=locks,
        prior_certified_ir=None,
        document_maps=doc_maps,
        ocr_receipts=ocr_receipts,
        ontology_waivers=ont_waivers,
        policy=view.settings_snapshot.cegar_policy,
        modeling_preferences=view.settings_snapshot.modeling_preferences,
        persisted_waivers=persisted_waivers,
        active_modeling_decisions=tuple(active_decisions),
        real_row_proving=False,
    )


def _load_wave_v6_report(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    wave_id: str | None,
    wave_number: int,
    ir_sha256: str,
) -> VerifierReport | None:
    if wave_id:
        rcpt_json = runtime_store.get_verify_receipt(project_id, wave_id, ir_sha256)
        if rcpt_json:
            return VerifierReport.model_validate_json(rcpt_json)

    step6_runs = list_project_runs(
        runtime_store, project_id, step="step6", project_service=project_service
    )
    for rs in step6_runs:
        res = load_cegar_result(runtime_store, project_id, rs.run_id)
        if res is not None and res.wave_number == wave_number:
            return res.verifier_report
    return None


def _union_conflicts(diags: Sequence[VerifierDiagnostic]) -> list[str]:
    return sorted({did for d in diags for did in d.conflicting_decision_ids})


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
    clean_pid, eff_limit, eff_offset, target_wave, ir_env, freshness = prepare_vault_read_context(
        project_service, project_id, wave_id=wave_id, limit=limit, offset=offset
    )
    ir = CertifiedVaultIR.model_validate(ir_env.payload)
    eff_wave_id = target_wave.wave_id if target_wave else wave_id
    ctx = _load_lightweight_context(project_service, clean_pid, eff_wave_id)
    report = run_v1_to_v6_gates(ir, ctx, prover=None, include_v6b=True)
    active_decisions = list(ctx.active_modeling_decisions) or load_effective_active_decisions(
        project_service, clean_pid, wave_id=eff_wave_id
    )
    attach_conflicting_decision_ids(
        report, ir, ontology=ctx.ontology, active_decisions=active_decisions
    )
    waiver_by_rule: dict[tuple[str, str], str] = {}
    v1b_waiver_by_rule: dict[str, str] = {}
    for w in [*ir.justifications, *ctx.persisted_waivers]:
        waiver_by_rule[(w.rule_id, w.entity_name)] = w.waiver_id
        waiver_by_rule.setdefault((w.rule_id, "*"), w.waiver_id)
        if w.actor == "human" or w.reviewed_by_v7:
            v1b_waiver_by_rule.setdefault(w.rule_id, w.waiver_id)
    for ow in ctx.ontology_waivers:
        waiver_by_rule[(ow.rule_id, ow.concept_uri)] = ow.waiver_id
        v1b_waiver_by_rule.setdefault(ow.rule_id, ow.waiver_id)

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
        elif is_waivable and (v1_wid := v1b_waiver_by_rule.get(r_id)):
            rows.append(
                ScorecardCheckRow(
                    gate=g_id,
                    rule_id=r_id,
                    title=title,
                    severity="INFO",
                    status="WAIVED",
                    source_layer="project_sqlite",
                    waivable=True,
                    waiver_id=v1_wid,
                    plain_reason=f"Waived for Wave {ir.wave_number} ({v1_wid}).",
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
            reason = first.message
            refs = sorted({m.entity_name for m in matched})
            conflicts = _union_conflicts(matched)
        else:
            wid = waiver_by_rule.get((ap_id, "*"))
            row_st = "WAIVED" if wid else "PASS"
            sev = "INFO"
            reason = f"No {ap_id} anti-pattern detected."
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

    v6_report = _load_wave_v6_report(
        project_service,
        runtime_store,
        clean_pid,
        eff_wave_id,
        ir.wave_number,
        ir_env.content_sha256,
    )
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
    return VaultScorecardResp(
        freshness=freshness, page=page_meta, checks=sliced, summary_counts=summary_counts
    )

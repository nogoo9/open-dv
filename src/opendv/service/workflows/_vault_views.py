"""Vault status summary and Guided UX view projection helpers for Step 6."""

from __future__ import annotations

from typing import Literal

from pydantic import ValidationError

from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.models.constraints import ConstraintsReport
from opendv.models.diagnostics import (
    AntiPatternJustification,
    ClarificationQuestion,
    HorizonQuestion,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import NextActionEnum
from opendv.models.ontology import GraphAOntology
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.scoring import VaultScoreReport
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import (
    DocumentScanPoolManifest,
    DocumentScanPoolSummary,
    DraftPreviewRecord,
    GuidedRunView,
    VaultRunPreviewResp,
    VaultStatusResp,
)
from opendv.models.wire_dtos_visibility import VaultZoneId
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.guided_translator import GuidedUxTranslator
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    list_project_runs,
    load_active_certified_ir,
    load_latest_run_state,
    validate_project_id_or_error,
)
from opendv.service.workflows._runtime_ir_blobs import hydrate_draft_preview
from opendv.service.workflows._vault_decisions import load_effective_active_decisions
from opendv.service.workflows._vault_revisions import load_cegar_result
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    compute_freshness_envelope,
    load_active_ontology_raw,
    validate_page_bounds,
)
from opendv.service.workflows._visibility_lineage import project_lineage_from_ir_dict
from opendv.service.workflows._visibility_vault import _ir_dict_summaries


def _require_step6_run_state(
    runtime_store: RuntimeCoordinationStore,
    clean_pid: str,
    run_id: str,
) -> RunStateResp:
    loaded = load_latest_run_state(runtime_store, clean_pid, run_id)
    if loaded.step != "step6":
        raise OpenDVError(
            f"Step 6 run '{run_id}' not found in project '{clean_pid}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return loaded


def _load_waivers_for_wave(
    project_service: ProjectService,
    project_id: str,
    eff_wave_id: str | None,
) -> dict[str, AntiPatternJustification]:
    by_id: dict[str, AntiPatternJustification] = {}
    for art in list_all_project_artifacts(
        project_service, project_id, kind=ArtifactKind.VAULT_WAIVER, include_payload=True
    ):
        if art.payload is None:
            continue
        if eff_wave_id is not None and art.wave_id not in (eff_wave_id, None):
            continue
        item = AntiPatternJustification.model_validate(art.payload)
        by_id[item.waiver_id] = item
    return by_id


def build_vault_status(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    run_id: str | None = None,
    holds_only: bool = False,
) -> VaultStatusResp:
    """Summarize project vault certification, wave pointers, open holds, and waivers."""
    clean_pid = validate_project_id_or_error(project_id)
    view = project_service.get_project_view(clean_pid)
    open_wave = (
        next((w for w in view.waves if w.wave_id == view.open_wave_id), None)
        if view.open_wave_id is not None
        else None
    )
    sealed_wave = (
        next((w for w in view.waves if w.wave_id == view.latest_sealed_wave_id), None)
        if view.latest_sealed_wave_id is not None
        else None
    )
    cert_status = (
        open_wave.certification_status
        if open_wave is not None
        else (sealed_wave.certification_status if sealed_wave is not None else None)
    )
    eff_wave = open_wave or sealed_wave
    freshness = compute_freshness_envelope(
        project_service, clean_pid, wave_id=eff_wave.wave_id if eff_wave is not None else None
    )

    waived: list[AntiPatternJustification] = []
    if not holds_only:
        by_id = _load_waivers_for_wave(
            project_service, clean_pid, eff_wave.wave_id if eff_wave is not None else None
        )
        eff_ir_rev_id = (
            eff_wave.active_vault_ir_rev_id if eff_wave is not None else None
        ) or view.active_vault_ir_rev_id
        if eff_ir_rev_id is not None:
            ir_env = project_service.get_artifact(
                clean_pid, revision_id=eff_ir_rev_id, include_payload=True
            )
            if ir_env.payload is not None:
                active_ir = CertifiedVaultIR.model_validate(ir_env.payload)
                for just in active_ir.justifications:
                    if just.waiver_id not in by_id and (
                        just.reviewed_by_v7 or just.actor == "human"
                    ):
                        by_id[just.waiver_id] = just
        waived = list(by_id.values())

    run_state: RunStateResp | None = None
    if run_id is not None:
        run_state = _require_step6_run_state(runtime_store, clean_pid, run_id)
    else:
        step6_runs = list_project_runs(
            runtime_store, clean_pid, step="step6", project_service=project_service
        )
        if eff_wave is not None:
            if eff_wave.status == "OPEN" and step6_runs:
                newest = step6_runs[0]
                if (
                    newest.status in ("RUNNING", "QUEUED")
                    and load_cegar_result(runtime_store, clean_pid, newest.run_id) is None
                ):
                    if newest.status == "RUNNING":
                        from opendv.service.workflows._vault_run import (
                            reconcile_orphaned_step6_state,
                        )

                        newest = reconcile_orphaned_step6_state(
                            project_service, runtime_store, clean_pid, newest
                        )
                    if newest.status in ("RUNNING", "QUEUED"):
                        run_state = newest
            if run_state is None:
                for cand in step6_runs:
                    cand_res = load_cegar_result(runtime_store, clean_pid, cand.run_id)
                    if cand_res is not None and cand_res.wave_number == eff_wave.wave_number:
                        run_state = cand
                        break
            if run_state is None and eff_wave.status == "OPEN" and step6_runs:
                first_res = load_cegar_result(runtime_store, clean_pid, step6_runs[0].run_id)
                if first_res is None:
                    run_state = step6_runs[0]
        elif step6_runs:
            run_state = step6_runs[0]

    if run_state is None:
        return VaultStatusResp(
            project_id=clean_pid,
            open_wave_id=view.open_wave_id,
            latest_sealed_wave_id=view.latest_sealed_wave_id,
            active_vault_ir_rev_id=view.active_vault_ir_rev_id,
            certification_status=cert_status,
            run_id=None,
            status=None,
            next_action=None,
            open_holds=[],
            waived_rules=waived,
            freshness=freshness,
        )

    if run_state.status == "RUNNING":
        from opendv.service.workflows._vault_run import reconcile_orphaned_step6_state

        run_state = reconcile_orphaned_step6_state(
            project_service, runtime_store, clean_pid, run_state
        )
    cegar_res = load_cegar_result(runtime_store, clean_pid, run_state.run_id)
    status_val = cegar_res.status if cegar_res is not None else run_state.status
    next_act: NextActionEnum | None = cegar_res.next_action if cegar_res is not None else None
    if next_act is None:
        fallback_map: dict[str, NextActionEnum] = {
            "COMPLETED": "READY_FOR_DOWNSTREAM",
            "HOLD_CHECKPOINTED": "ASK_HUMAN_HOLD",
            "UNCERTIFIED_DRAFT": "REPAIR_DRAFT_IR",
            "FAILED": "FAILED",
        }
        next_act = fallback_map.get(run_state.status)

    open_holds: list[ClarificationQuestion | HorizonQuestion] = []
    if run_state.status == "HOLD_CHECKPOINTED":
        if cegar_res is not None and cegar_res.pending_questions:
            open_holds = list(cegar_res.pending_questions)
        else:
            open_holds = list(run_state.pending_questions)

    return VaultStatusResp(
        project_id=clean_pid,
        open_wave_id=view.open_wave_id,
        latest_sealed_wave_id=view.latest_sealed_wave_id,
        active_vault_ir_rev_id=view.active_vault_ir_rev_id,
        certification_status=cert_status,
        run_id=run_state.run_id,
        status=status_val,
        next_action=next_act,
        open_holds=open_holds,
        waived_rules=waived,
        freshness=freshness,
    )


def build_vault_guided_view(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    translator: GuidedUxTranslator,
    project_id: str,
    run_id: str | None = None,
) -> GuidedRunView:
    """Project latest Step 4/6 state into plain-English GuidedRunView."""
    view = project_service.get_project_view(project_id)
    all_runs = list_project_runs(runtime_store, project_id, project_service=project_service)
    if run_id is not None:
        run_state = load_latest_run_state(runtime_store, project_id, run_id)
    elif all_runs:
        run_state = all_runs[0]
    else:
        run_state = RunStateResp(
            run_id="idle",
            project_id=project_id,
            step="step6",
            status="QUEUED",
            policy=view.settings_snapshot.cegar_policy,
            phase="awaiting_build",
            attempt=0,
            budget_turns_used=0,
            budget_tokens_used=0,
        )

    step4_held = next(
        (r for r in all_runs if r.step == "step4" and r.status == "HOLD_CHECKPOINTED"),
        None,
    )
    cegar_res = (
        load_cegar_result(runtime_store, project_id, run_state.run_id)
        if run_state.run_id != "idle"
        else None
    )
    ckpt = (
        ServiceRunCheckpointStore(
            runtime_store, project_id, project_service=project_service
        ).load_checkpoint(run_state.run_id)
        if run_state.run_id != "idle"
        else None
    )
    cert_ir = cegar_res.certified_ir if cegar_res is not None else None
    if cert_ir is None and view.active_vault_ir_rev_id is not None:
        cert_ir = load_active_certified_ir(project_service, project_id)
    eff_wave_id = view.open_wave_id or view.latest_sealed_wave_id
    run_wave = (
        next((w for w in view.waves if w.wave_number == cegar_res.wave_number), None)
        if cegar_res is not None
        else None
    )
    dec_wave_id = run_wave.wave_id if run_wave is not None else eff_wave_id
    diags = []
    if cegar_res is not None and cegar_res.verifier_report is not None:
        active_decisions = load_effective_active_decisions(
            project_service, project_id, wave_id=dec_wave_id
        )
        ont: GraphAOntology | None = None
        ont_rev_id = (run_wave.ontology_rev_id if run_wave is not None else None) or (
            view.active_ontology_rev_id
        )
        if ont_rev_id is not None:
            ont_env = project_service.get_artifact(
                project_id, revision_id=ont_rev_id, include_payload=True
            )
            if isinstance(ont_env.payload, dict):
                ont = GraphAOntology.model_validate(ont_env.payload)
        report_copy = cegar_res.verifier_report.model_copy(deep=True)
        attach_conflicting_decision_ids(
            report_copy,
            cert_ir or cegar_res.draft_ir,
            ontology=ont,
            active_decisions=active_decisions,
        )
        diags = list(report_copy.all_diagnostics)
    cert_status: Literal["UNCERTIFIED", "CERTIFIED_FAST", "CERTIFIED"] | None = None
    if cegar_res is not None and cegar_res.status in ("CERTIFIED", "CERTIFIED_FAST"):
        cert_status = cegar_res.status
    elif cert_ir is not None and run_state.status == "COMPLETED":
        cert_status = "CERTIFIED_FAST" if run_state.policy == "fast" else "CERTIFIED"

    persisted_waiver_ids = list(_load_waivers_for_wave(project_service, project_id, eff_wave_id))
    ir_waiver_ids = [j.waiver_id for j in cert_ir.justifications] if cert_ir is not None else []
    merged_waiver_ids = list(dict.fromkeys([*ir_waiver_ids, *persisted_waiver_ids]))

    eff_step4_run_id = (
        run_state.run_id
        if run_state.step == "step4"
        else (
            step4_held.run_id
            if step4_held is not None
            else next((r.run_id for r in all_runs if r.step == "step4"), None)
        )
    )
    doc_scan_summary: DocumentScanPoolSummary | None = None
    doc_telemetry: dict[str, int] = {}
    if eff_step4_run_id is not None:
        doc_telemetry = {
            "doc_scan_llm_calls": 0,
            "doc_scan_fallback": 0,
            "blocks_stripped_boilerplate": 0,
            "blocks_shrunk_pii": 0,
            "control_chars_scrubbed": 0,
            "citations_verified": 0,
            "citations_rejected_v4": 0,
            "contradictions_count": 0,
            "doc_browse_calls_used": 0,
        }
        scan_rec = runtime_store.get_run_state(
            project_id, eff_step4_run_id, "document_scan_pool"
        )
        if scan_rec is not None:
            try:
                manifest = DocumentScanPoolManifest.model_validate_json(scan_rec.payload_json)
            except ValidationError:
                manifest = None
            if manifest is not None:
                doc_scan_summary = DocumentScanPoolSummary(
                    decoded_guesses=list(manifest.table_guesses),
                    table_doc_groups=dict(manifest.cluster_pools),
                    global_policy_sections=list(manifest.global_policy_section_keys),
                    gating_counts=dict(manifest.gating_counts),
                )
                doc_telemetry["doc_scan_llm_calls"] = int(manifest.llm_calls_used)
                doc_telemetry["doc_scan_fallback"] = 1 if manifest.fallback_triggered else 0

        s4_ckpt = ServiceRunCheckpointStore(
            runtime_store, project_id, project_service=project_service
        ).load_checkpoint(eff_step4_run_id)
        if s4_ckpt is not None:
            raw_b = s4_ckpt.resume_payload.get("doc_browse_calls_used")
            if isinstance(raw_b, int) and not isinstance(raw_b, bool):
                doc_telemetry["doc_browse_calls_used"] = max(0, raw_b)

        s4_events = runtime_store.tail_run_events(
            project_id, eff_step4_run_id, since_seq=0
        ).events
        for ev in s4_events:
            rm = ev.payload.get("enrichment_retrieval_metrics")
            if isinstance(rm, dict):
                for rk in (
                    "blocks_stripped_boilerplate",
                    "blocks_shrunk_pii",
                    "control_chars_scrubbed",
                ):
                    rv = rm.get(rk)
                    if isinstance(rv, int) and not isinstance(rv, bool):
                        doc_telemetry[rk] = max(doc_telemetry[rk], rv)
            vm = ev.payload.get("enrichment_verification_metrics")
            if isinstance(vm, dict):
                for vk in ("citations_verified", "citations_rejected_v4"):
                    vv = vm.get(vk)
                    if isinstance(vv, int) and not isinstance(vv, bool):
                        doc_telemetry[vk] = max(doc_telemetry[vk], vv)

        contradictions_total = 0
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=True,
            include_payload=True,
        ):
            if not isinstance(art.payload, dict):
                continue
            cand = StagedCandidateSpec.model_validate(art.payload)
            if cand.status not in ("PROMOTED", "DISMISSED"):
                contradictions_total += len(cand.contradictions)
        doc_telemetry["contradictions_count"] = contradictions_total

    score_report: VaultScoreReport | None = None
    constraints_report: ConstraintsReport | None = None
    if cert_ir is not None:
        from opendv.service.vault_analysis_svc import VaultAnalysisService

        constraints_report, score_report = VaultAnalysisService().evaluate_reports_managed(
            project_service,
            runtime_store,
            project_id,
            wave_id=dec_wave_id,
            ir_override=cert_ir,
        )

    return translator.translate_run_view(
        run_state,
        certified_ir=cert_ir,
        draft_ir=cegar_res.draft_ir if cegar_res is not None else None,
        diagnostics=diags,
        v7_verdict=cegar_res.v7_verdict if cegar_res is not None else None,
        v8_verdict=cegar_res.v8_verdict if cegar_res is not None else None,
        checkpoint=ckpt,
        step4_run_id=eff_step4_run_id,
        step4_pending_questions=(
            [q for q in step4_held.pending_questions if isinstance(q, ClarificationQuestion)]
            if step4_held is not None
            else ()
        ),
        ontology_rev_id=view.active_ontology_rev_id,
        policy=run_state.policy or view.settings_snapshot.cegar_policy,
        certification_status=cert_status,
        wave_number=cert_ir.wave_number if cert_ir is not None else 1,
        attempt=run_state.attempt,
        energy_e=cegar_res.final_energy_e if cegar_res is not None else None,
        waiver_ids=merged_waiver_ids,
        advisories=cegar_res.advisories if cegar_res is not None else (),
        document_scan_summary=doc_scan_summary,
        doc_telemetry=doc_telemetry or None,
        score_report=score_report,
        constraints_report=constraints_report,
    )


def build_vault_run_preview(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    *,
    zone: VaultZoneId | str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
    focus_entity: str | None = None,
) -> VaultRunPreviewResp:
    """Project an uncertified post-L1 live draft snapshot into VaultRunPreviewResp."""
    clean_pid = validate_project_id_or_error(project_id)
    eff_limit, eff_offset = validate_page_bounds(limit, offset)
    project_service.get_project_view(clean_pid)
    _require_step6_run_state(runtime_store, clean_pid, run_id)

    raw_preview = runtime_store.get_draft_preview(clean_pid, run_id)
    if raw_preview is None:
        raise OpenDVError(
            f"Draft preview for run '{run_id}' in project '{clean_pid}' is not yet available.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    rec = DraftPreviewRecord.model_validate_json(raw_preview)
    rec = hydrate_draft_preview(rec, runtime_store, clean_pid, project_service=project_service)
    if rec.certified_ir is None:
        raise OpenDVError(
            f"Draft preview IR blob for run '{run_id}' in project '{clean_pid}' is unavailable.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    ir_payload = rec.certified_ir
    summaries = _ir_dict_summaries(ir_payload, rec.wave_number)

    zone_counts: dict[VaultZoneId, int] = {"Z0": 0, "Z1": 0, "Z2": 0, "Z3": 0, "Z4": 0}
    for item in summaries:
        zone_counts[item.zone] = zone_counts.get(item.zone, 0) + 1

    zone_clean = zone.strip().upper() if zone and zone.strip() else None
    if zone_clean is not None and zone_clean not in ("Z0", "Z1", "Z2", "Z3", "Z4"):
        raise OpenDVError(
            f"Invalid zone '{zone}'; expected one of Z0, Z1, Z2, Z3, Z4.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    q_clean = (q or "").strip().lower()
    filtered = [
        item
        for item in summaries
        if (zone_clean is None or item.zone == zone_clean)
        and (
            not q_clean
            or q_clean in item.entity_name.lower()
            or q_clean in (item.parent_or_hub or "").lower()
            or q_clean in item.plain_summary.lower()
        )
    ]
    page_meta, sliced_entities = build_page_meta(
        filtered,
        limit=eff_limit,
        offset=eff_offset,
        facets={"zone": {str(k): v for k, v in zone_counts.items()}},
    )
    _, ont_raw = load_active_ontology_raw(project_service, clean_pid)
    lineage = project_lineage_from_ir_dict(
        ir_payload, ont_raw=ont_raw, focus_entity=focus_entity, max_nodes=60
    )
    return VaultRunPreviewResp(
        is_preview=True,
        run_id=rec.run_id,
        attempt=rec.attempt,
        max_attempts=rec.max_attempts,
        energy_e=rec.energy_e,
        v1_v6_fail_count=rec.v1_v6_fail_count,
        v6b_fail_count=rec.v6b_fail_count,
        v7_score=rec.v7_score,
        zone_counts=zone_counts,
        entities=sliced_entities,
        page=page_meta,
        lineage=lineage,
    )


__all__ = ["build_vault_guided_view", "build_vault_run_preview", "build_vault_status"]

"""Shared Vault analysis context loader for Scorecard, Constraints, Scoring, and Simulator."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from opendv.modeling import DVModelingResult
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.diagnostics import (
    AntiPatternJustification,
    HorizonCriticVerdict,
    IRProverReport,
)
from opendv.models.events import OcrPageReceipt
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.project import OntologyWaiverSpec
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind, ProjectView, WaveRecord
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.models.wire_dtos_visibility import FreshnessEnvelope
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._run_adapters import list_project_runs, validate_project_id_or_error
from opendv.service.workflows._runtime_ir_blobs import hydrate_attempt_snapshot
from opendv.service.workflows._vault_decisions import load_effective_active_decisions
from opendv.service.workflows._vault_helpers import (
    load_conformance_and_mounts,
    load_wave_waivers_and_assumptions,
    resolve_wave_ontology_rev_id,
)
from opendv.service.workflows._vault_revisions import (
    load_cegar_result,
    resolve_evolution_lock_for_wave,
)
from opendv.service.workflows._visibility_freshness import (
    compute_freshness_envelope,
    prepare_vault_read_context,
    validate_page_bounds,
)
from opendv.verifier import VerifierContext, VerifierReport


@dataclass(frozen=True, slots=True)
class VaultAnalysisContext:
    """Resolved wave, IR, ontology, profiles, locks, waivers, V6/V8, and draft snapshot."""

    project_id: str
    limit: int
    offset: int
    view: ProjectView
    target_wave: WaveRecord | None
    prior_wave: WaveRecord | None
    eff_wave_id: str | None
    wave_status: Literal["OPEN", "SEALED"]
    ir_env: ArtifactEnvelope | None
    ir: CertifiedVaultIR
    ir_sha256: str
    freshness: FreshnessEnvelope
    ontology: GraphAOntology | None
    profiles: list[SourceProfile]
    locks: EvolutionLockSpec | None
    prior_ir: CertifiedVaultIR | None
    persisted_waivers: list[AntiPatternJustification]
    ontology_waivers: list[OntologyWaiverSpec]
    horizon_assumptions: list[HorizonAssumptionSpec]
    active_decisions: list[ProjectModelingDecision]
    modeling_preferences: ModelingPreferences
    verifier_ctx: VerifierContext
    v6_report: VerifierReport | None
    prover_report: IRProverReport | None
    prover_matched_sha: bool
    v8_run_id: str | None
    v8_verdict: HorizonCriticVerdict | None
    v8_ir_sha256: str | None
    draft_ir: DraftVaultIR | None


def _resolve_ontology_for_wave(
    project_service: ProjectService,
    project_id: str,
    view: ProjectView,
    target_wave: WaveRecord | None,
) -> GraphAOntology | None:
    ont_rev_id = resolve_wave_ontology_rev_id(project_service, project_id, view, target_wave)
    if ont_rev_id is None:
        return None
    env = project_service.get_artifact(project_id, revision_id=ont_rev_id, include_payload=True)
    if isinstance(env.payload, dict):
        return GraphAOntology.model_validate(env.payload)
    return None


def _resolve_prior_wave_and_ir(
    project_service: ProjectService,
    project_id: str,
    view: ProjectView,
    target_wave: WaveRecord | None,
) -> tuple[WaveRecord | None, CertifiedVaultIR | None]:
    prior_candidates = [
        w
        for w in view.waves
        if w.status == "SEALED" and (target_wave is None or w.wave_number < target_wave.wave_number)
    ]
    prior_wave = max(prior_candidates, key=lambda w: w.wave_number, default=None)
    if prior_wave is None:
        return None, None
    prior_ir_rev_id = prior_wave.active_vault_ir_rev_id
    if prior_ir_rev_id is None:
        pin = resolve_sealed_wave_pin(
            project_service, project_id, prior_wave.wave_id, role="vault_ir"
        )
        prior_ir_rev_id = pin.revision_id if pin is not None else None
    if prior_ir_rev_id is None:
        return prior_wave, None
    env = project_service.get_artifact(
        project_id, revision_id=prior_ir_rev_id, include_payload=True
    )
    if isinstance(env.payload, dict):
        return prior_wave, CertifiedVaultIR.model_validate(env.payload)
    return prior_wave, None


def _resolve_runtime_v6_v8_and_draft(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    eff_wave_id: str | None,
    ir: CertifiedVaultIR,
    ir_sha256: str,
    ir_env: ArtifactEnvelope | None,
    include_draft: bool,
) -> tuple[
    VerifierReport | None,
    IRProverReport | None,
    bool,
    str | None,
    HorizonCriticVerdict | None,
    str | None,
    DraftVaultIR | None,
]:
    step6_runs = list_project_runs(
        runtime_store, project_id, step="step6", project_service=project_service
    )
    cegar_entries: list[tuple[str, DVModelingResult | None, str | None]] = []
    for rs in step6_runs:
        res = load_cegar_result(runtime_store, project_id, rs.run_id)
        res_sha = (
            sha256_jcs(res.certified_ir.model_dump(mode="json"))
            if res is not None and res.certified_ir is not None
            else None
        )
        cegar_entries.append((rs.run_id, res, res_sha))

    v6_report: VerifierReport | None = None
    if eff_wave_id:
        rcpt_json = runtime_store.get_verify_receipt(project_id, eff_wave_id, ir_sha256)
        if rcpt_json:
            v6_report = VerifierReport.model_validate_json(rcpt_json)
    if v6_report is None:
        for _rid, res, res_sha in cegar_entries:
            if res is not None and res_sha == ir_sha256 and res.verifier_report is not None:
                v6_report = res.verifier_report
                break
    prover_report = v6_report.prover_report if v6_report is not None else None
    prover_matched_sha = prover_report is not None

    v8_run_id: str | None = None
    v8_verdict: HorizonCriticVerdict | None = None
    v8_ir_sha256: str | None = None
    for rid, res, res_sha in cegar_entries:
        if res is not None and res_sha == ir_sha256 and res.v8_verdict is not None:
            v8_run_id = rid
            v8_verdict = res.v8_verdict
            v8_ir_sha256 = res_sha
            break
    if v8_verdict is None:
        for rid, res, res_sha in cegar_entries:
            if res is not None and res.wave_number == ir.wave_number:
                if res.v8_verdict is not None:
                    v8_run_id = rid
                    v8_verdict = res.v8_verdict
                    v8_ir_sha256 = res_sha
                    break
                if v8_run_id is None:
                    v8_run_id = rid

    draft_ir: DraftVaultIR | None = None
    if include_draft:
        active_run_id = ir_env.run_id if ir_env is not None and ir_env.run_id else None
        if active_run_id is None:
            for rid, res, res_sha in cegar_entries:
                if res is not None and res_sha == ir_sha256:
                    active_run_id = rid
                    break
        if active_run_id is None:
            for rid, res, _ in cegar_entries:
                if res is not None and res.wave_number == ir.wave_number:
                    active_run_id = rid
                    break
        if active_run_id is not None:
            snaps = runtime_store.list_run_states(
                project_id, "attempt_snapshot", run_id=active_run_id
            )
            if snaps:
                latest_snap_rec = max(snaps, key=lambda r: (r.seq, r.updated_at))
                snap = AttemptSnapshotSpec.model_validate_json(latest_snap_rec.payload_json)
                snap = hydrate_attempt_snapshot(
                    snap, runtime_store, project_id, project_service=project_service
                )
                draft_ir = snap.draft_ir
            if draft_ir is None:
                matched_res = next(
                    (res for rid, res, _ in cegar_entries if rid == active_run_id), None
                )
                if matched_res is None:
                    matched_res = load_cegar_result(runtime_store, project_id, active_run_id)
                if matched_res is not None:
                    draft_ir = matched_res.draft_ir

    return (
        v6_report,
        prover_report,
        prover_matched_sha,
        v8_run_id,
        v8_verdict,
        v8_ir_sha256,
        draft_ir,
    )


def load_vault_analysis_context(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    wave_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    include_docs: bool = False,
    include_draft: bool = False,
    ir_override: CertifiedVaultIR | None = None,
) -> VaultAnalysisContext:
    """Load wave-scoped Vault analysis context with strict JCS matching for V6/V8."""
    if ir_override is None:
        clean_pid, eff_limit, eff_offset, target_wave, ir_env, freshness = (
            prepare_vault_read_context(
                project_service, project_id, wave_id=wave_id, limit=limit, offset=offset
            )
        )
        view = project_service.get_project_view(clean_pid)
        ir = CertifiedVaultIR.model_validate(ir_env.payload)
    else:
        clean_pid = validate_project_id_or_error(project_id)
        eff_limit, eff_offset = validate_page_bounds(limit, offset)
        view = project_service.get_project_view(clean_pid)
        eff_sel_wid = wave_id or view.open_wave_id or view.latest_sealed_wave_id
        target_wave = resolve_wave_record(view, eff_sel_wid) if eff_sel_wid else None
        ir_env = None
        ir = ir_override
        freshness = compute_freshness_envelope(
            project_service,
            clean_pid,
            wave_id=target_wave.wave_id if target_wave else wave_id,
        )

    eff_wave_id = target_wave.wave_id if target_wave is not None else wave_id
    wave_status: Literal["OPEN", "SEALED"] = (
        "SEALED" if target_wave is not None and target_wave.status == "SEALED" else "OPEN"
    )
    ir_sha256 = sha256_jcs(ir.model_dump(mode="json"))

    ontology = _resolve_ontology_for_wave(project_service, clean_pid, view, target_wave)
    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, clean_pid, wave_id=eff_wave_id
    )
    profiles = [p for p in loaded_profiles if p.tables]

    horizon_assumptions, ontology_waivers, persisted_waivers = (
        load_wave_waivers_and_assumptions(project_service, clean_pid, target_wave)
    )
    conformance_pack, mounted_contracts, logical_ports = load_conformance_and_mounts(
        project_service, clean_pid, target_wave
    )
    prior_wave, prior_ir = _resolve_prior_wave_and_ir(
        project_service, clean_pid, view, target_wave
    )
    if wave_status == "SEALED" and target_wave is not None:
        locks = resolve_evolution_lock_for_wave(
            project_service, clean_pid, target_wave.wave_id, ir
        )
    elif prior_wave is not None:
        locks = resolve_evolution_lock_for_wave(
            project_service, clean_pid, prior_wave.wave_id, prior_ir
        )
    else:
        locks = None

    active_decisions = load_effective_active_decisions(
        project_service, clean_pid, wave_id=eff_wave_id
    )
    doc_maps: list[DocumentMap] = []
    ocr_receipts: list[OcrPageReceipt] = []
    if include_docs:
        doc_maps = [
            DocumentMap.model_validate(a.payload)
            for a in list_all_project_artifacts(
                project_service,
                clean_pid,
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
                clean_pid,
                kind=ArtifactKind.OCR_RECEIPT,
                is_active_only=False,
                include_payload=True,
            )
            if isinstance(a.payload, dict)
        ]

    prefs = view.settings_snapshot.modeling_preferences
    verifier_ctx = VerifierContext(
        profiles=profiles,
        ontology=ontology,
        evolution_locks=locks,
        prior_certified_ir=prior_ir,
        document_maps=doc_maps,
        ocr_receipts=ocr_receipts,
        ontology_waivers=ontology_waivers,
        policy=view.settings_snapshot.cegar_policy,
        modeling_preferences=prefs,
        persisted_waivers=persisted_waivers,
        active_modeling_decisions=tuple(active_decisions),
        real_row_proving=False,
        conformance_pack=conformance_pack,
        mounted_contracts=mounted_contracts,
        logical_ports=logical_ports,
    )

    (
        v6_report,
        prover_report,
        prover_matched_sha,
        v8_run_id,
        v8_verdict,
        v8_ir_sha256,
        draft_ir,
    ) = _resolve_runtime_v6_v8_and_draft(
        project_service,
        runtime_store,
        clean_pid,
        eff_wave_id=eff_wave_id,
        ir=ir,
        ir_sha256=ir_sha256,
        ir_env=ir_env,
        include_draft=include_draft,
    )

    return VaultAnalysisContext(
        project_id=clean_pid,
        limit=eff_limit,
        offset=eff_offset,
        view=view,
        target_wave=target_wave,
        prior_wave=prior_wave,
        eff_wave_id=eff_wave_id,
        wave_status=wave_status,
        ir_env=ir_env,
        ir=ir,
        ir_sha256=ir_sha256,
        freshness=freshness,
        ontology=ontology,
        profiles=profiles,
        locks=locks,
        prior_ir=prior_ir,
        persisted_waivers=persisted_waivers,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        active_decisions=active_decisions,
        modeling_preferences=prefs,
        verifier_ctx=verifier_ctx,
        v6_report=v6_report,
        prover_report=prover_report,
        prover_matched_sha=prover_matched_sha,
        v8_run_id=v8_run_id,
        v8_verdict=v8_verdict,
        v8_ir_sha256=v8_ir_sha256,
        draft_ir=draft_ir,
    )


__all__ = ["VaultAnalysisContext", "load_vault_analysis_context"]

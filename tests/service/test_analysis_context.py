"""Unit & service integration tests for VaultAnalysisService, context loader, and Guided UX."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from opendv.modeling._model_helpers import attach_wave_delta
from opendv.modeling import DVModelingResult
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    LiteralExpr,
)
from opendv.models.diagnostics import HorizonCriticVerdict
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.project import HorizonAssumptionSpec, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    RunStateRecord,
    WaveMutation,
    WavePinOp,
)
from opendv.models.scoring import PatchCandidateInput
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import CertifiedSatelliteSpec, CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec, BucketAOperatorCall
from opendv.service.app_service import OpenDVService
from opendv.service.guided_translator import (
    FORBIDDEN_GUIDED_JARGON,
    GuidedUxTranslator,
    contains_forbidden_jargon,
)
from opendv.service.vault_analysis_svc import VaultAnalysisService
from opendv.service.workflows._vault_analysis_context import load_vault_analysis_context
from opendv.service.workflows._vault_helpers import load_wave_waivers_and_assumptions
from opendv.service.workflows._vault_revisions import save_cegar_result
from opendv.service.workflows._vault_views import build_vault_guided_view
from opendv.service.workflows._visibility_vault import list_vault_entities
from opendv.verifier.l1_codemods import run_l1_codemods
from opendv.verifier.v2_5_gates import build_evolution_lock_from_certified, run_v1_to_v6_gates


def _build_sample_draft_and_profiles(
    *,
    wave_number: int = 1,
    amount_type: str = "INT32",
    source_id: str = "src1",
    table_id: str = "src1:orders",
) -> tuple[DraftVaultIR, list[SourceProfile]]:
    draft = DraftVaultIR(
        project_id="proj-ctx",
        wave_number=wave_number,
        ontology_version="1.0.0",
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=table_id,
                        col_name="order_id",
                        source_id=source_id,
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_core",
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"amount": "amount"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="amount",
                        logical_type=amount_type,  # type: ignore[arg-type]
                        nullable=True,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=table_id,
                col_name="order_id",
                disposition="MODELED",
                target_ref="hub_order.order_id",
            ),
            ColumnTriageEntry(
                table_id=table_id,
                col_name="amount",
                disposition="MODELED",
                target_ref="sat_order_core.amount",
            ),
        ],
    )
    profiles = [
        SourceProfile(
            source_id=source_id,
            schema_fingerprint=f"fp-{source_id}",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=table_id,
                    table_name="orders",
                    row_count_est=50,
                    columns=[
                        ColumnProfile(
                            col_name="order_id",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=50,
                        ),
                        ColumnProfile(
                            col_name="amount",
                            sql_type="INTEGER",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=25,
                        ),
                    ],
                )
            ],
        )
    ]
    return draft, profiles


def _seed_managed_project(
    tmp_path: Path,
) -> tuple[OpenDVService, str, str, str, str, DraftVaultIR, CertifiedVaultIR, list[SourceProfile]]:
    ws = tmp_path / "ws"
    ws.mkdir()
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="proj-ctx", domain_namespace="opendv_test"))

    db_file = ws / "orders.csv"
    db_file.write_text("order_id,amount\nO1,10\n", encoding="utf-8")
    src_sum = svc.attach_source(
        "proj-ctx",
        SourceAttachReq(
            kind="csv",
            uri_or_filename=str(db_file),
        ),
    )
    actual_sid = src_sum.source_id
    actual_tid = f"{actual_sid}:orders"

    draft, profiles = _build_sample_draft_and_profiles(
        wave_number=1, amount_type="INT32", source_id=actual_sid, table_id=actual_tid
    )
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)
    # Add an AI_PROVENANCE_SATELLITE and a BusinessRuleSatSpec to exercise role mapping
    ai_sat = CertifiedSatelliteSpec(
        sat_name="sat_order_ai",
        sat_kind="AI_PROVENANCE_SATELLITE",
        parent_name="hub_order",
        source_id=actual_sid,
        source_table_id=actual_tid,
        attributes=[DraftField(name="claim", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
        physical_hints=PhysicalLayoutHints(),
    )
    bv_sat = BusinessRuleSatSpec(
        sat_name="bv_sat_order_net",
        parent_name="hub_order",
        parent_hk_col="hk_order",
        rule_id="RULE-1",
        inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_order", join_kind="ANCHOR")],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="net_flag",
                logical_type="INT64",
                expr=LiteralExpr(value=1, logical_type="INT64"),
            )
        ],
    )
    cert_ir = cert_ir.model_copy(
        update={
            "satellites": [*cert_ir.satellites, ai_sat],
            "business_rule_sats": [bv_sat],
        }
    )

    ont_w1 = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="opendv_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_name="OrderW1",
                concept_uri="urn:opendv:OrderW1",
                description="Wave 1 order concept",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
            )
        ],
    )
    ont_w2 = GraphAOntology(
        ontology_version="2.0.0",
        domain_namespace="opendv_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_name="OrderW2",
                concept_uri="urn:opendv:OrderW2",
                description="Wave 2 order concept",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
            )
        ],
    )
    meta = RevisionMetadata(actor="human", reason="seed")
    view = svc.project_service.get_project_view("proj-ctx")
    wid1 = view.open_wave_id or "wave-001"
    w1_lock: EvolutionLockSpec = build_evolution_lock_from_certified(cert_ir)
    ha_low_score = HorizonAssumptionSpec(
        assumption_id="ha-hq-v8-low-score",
        brk_code="BRK-01",
        title="Low score accept",
        notes="Ignored in constraints/scoring",
        steward_decision="ACCEPT",
    )
    ha_real = HorizonAssumptionSpec(
        assumption_id="ha-real-brk06",
        brk_code="BRK-06",
        title="Accept narrow numeric",
        notes="Intentional INT32",
        steward_decision="ACCEPT",
    )

    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-ctx",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-w1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid1,
                    content_sha256=sha256_jcs(ont_w1.model_dump(mode="json")),
                    payload=ont_w1.model_dump(mode="json"),
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="prof-w1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key=actual_sid,
                    wave_id=wid1,
                    content_sha256=sha256_jcs(profiles[0].model_dump(mode="json")),
                    payload=profiles[0].model_dump(mode="json"),
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ir-w1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid1,
                    run_id="run-w1",
                    content_sha256=sha256_jcs(cert_ir.model_dump(mode="json")),
                    payload=cert_ir.model_dump(mode="json"),
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="lock-w1",
                    kind=ArtifactKind.EVOLUTION_LOCK,
                    key="default",
                    wave_id=wid1,
                    content_sha256=sha256_jcs(w1_lock.model_dump(mode="json")),
                    payload=w1_lock.model_dump(mode="json"),
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ha-low",
                    kind=ArtifactKind.HORIZON_ASSUMPTION,
                    key="ha-hq-v8-low-score",
                    wave_id=wid1,
                    content_sha256=sha256_jcs(ha_low_score.model_dump(mode="json")),
                    payload=ha_low_score.model_dump(mode="json"),
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ha-real",
                    kind=ArtifactKind.HORIZON_ASSUMPTION,
                    key="ha-real-brk06",
                    wave_id=wid1,
                    content_sha256=sha256_jcs(ha_real.model_dump(mode="json")),
                    payload=ha_real.model_dump(mode="json"),
                    metadata=meta,
                ),
            ],
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid1,
                    status="SEALED",
                    ontology_rev_id="ont-w1",
                    active_vault_ir_rev_id="ir-w1",
                    evolution_lock_rev_id="lock-w1",
                    certification_status="CERTIFIED",
                ),
                WaveMutation(
                    action="insert",
                    wave_id="wave-002",
                    wave_number=2,
                    status="OPEN",
                ),
            ],
            pin_revisions=[
                WavePinOp(wave_id=wid1, role="ontology", revision_id="ont-w1"),
                WavePinOp(wave_id=wid1, role="vault_ir", revision_id="ir-w1"),
                WavePinOp(wave_id=wid1, role="evolution_lock", revision_id="lock-w1"),
                WavePinOp(wave_id=wid1, role="horizon_assumption", revision_id="ha-low"),
                WavePinOp(wave_id=wid1, role="horizon_assumption", revision_id="ha-real"),
            ],
            project_updates=ProjectHeadUpdate(
                active_ontology_rev_id="ont-w1",
                active_vault_ir_rev_id="ir-w1",
                open_wave_id="wave-002",
                latest_sealed_wave_id=wid1,
            ),
        )
    )
    # Now advance active ontology to ont_w2 on Wave 2 so Wave 1 pin isolation is tested
    view2 = svc.project_service.get_project_view("proj-ctx")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-ctx",
            required_lease_epoch=view2.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-w2",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id="wave-002",
                    parent_rev_id="ont-w1",
                    content_sha256=sha256_jcs(ont_w2.model_dump(mode="json")),
                    payload=ont_w2.model_dump(mode="json"),
                    metadata=meta,
                    deactivate_prior_active=True,
                ),
            ],
            project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-w2"),
        )
    )
    return svc, "proj-ctx", wid1, actual_sid, actual_tid, draft, cert_ir, profiles


def test_stateless_service_zero_store_and_containment(tmp_path: Path) -> None:
    svc = VaultAnalysisService()
    draft, profiles = _build_sample_draft_and_profiles(amount_type="INT32")
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)

    ir_file = tmp_path / "vault.json"
    prof_file = tmp_path / "profiles.json"
    draft_file = tmp_path / "draft.json"
    ir_file.write_text(cert_ir.model_dump_json(), encoding="utf-8")
    prof_file.write_text(json.dumps([p.model_dump(mode="json") for p in profiles]), encoding="utf-8")
    draft_file.write_text(draft.model_dump_json(), encoding="utf-8")

    c_resp = svc.analyze_stateless(
        ir_file, profile_path=prof_file, include_commitments=False, limit=10, offset=0
    )
    assert c_resp.freshness is None
    assert c_resp.page is None
    assert all(item.kind == "RISK" for item in c_resp.items)
    assert any(item.rule_id == "CON-TYP-001" for item in c_resp.items)

    s_resp = svc.evaluate_stateless(ir_file, profile_path=prof_file)
    assert s_resp.freshness is None
    assert s_resp.page is None
    assert 0.0 <= s_resp.report.overall_score <= 100.0
    assert s_resp.entity_items

    sim_resp = svc.simulate_stateless(
        draft_file,
        [
            PatchCandidateInput(
                patch_id="p-widen",
                ops=[
                    BucketAOperatorCall(
                        operator="WIDEN_TYPE_TO_DECIMAL",
                        sat_name="sat_order_core",
                        params={"target_column": "amount", "precision": "38", "scale": "10"},
                    )
                ],
            )
        ],
        ir_path=ir_file,
        profile_path=prof_file,
    )
    assert sim_resp.status == "READY"
    assert sim_resp.results[0].status == "APPLIED_VERIFIED"

    # Containment check: reject files outside allowed_roots
    confined = VaultAnalysisService(allowed_roots=[tmp_path / "allowed"])
    try:
        confined.analyze_stateless(ir_file)
    except OpenDVError as exc:
        assert exc.error_code in (
            ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    else:
        raise AssertionError("Expected containment error for file outside allowed_roots")


def test_sealed_wave_pin_ha_filter_and_entity_roles(tmp_path: Path) -> None:
    svc, pid, wid1, _sid, _tid, _draft, _cert_w1, _profiles = _seed_managed_project(tmp_path)
    try:
        # 1. OpenDVService exposes new analysis methods and removed get_vault_fragility
        assert not hasattr(svc, "get_vault_fragility")
        assert hasattr(svc, "get_vault_constraints")
        assert hasattr(svc, "get_vault_score")
        assert hasattr(svc, "simulate_vault_patches")

        # 2. Sealed Wave 1 resolves ont-w1 via resolve_sealed_wave_pin despite active ont-w2
        ctx_w1 = load_vault_analysis_context(svc.project_service, svc.runtime_store, pid, wave_id=wid1)
        assert ctx_w1.ontology is not None
        assert ctx_w1.ontology.concepts[0].concept_name == "OrderW1"
        assert ctx_w1.locks is not None
        assert "hub_order" in ctx_w1.locks.locked_hub_bks

        # 3. ha-hq-v8-low-score excluded from load_wave_waivers_and_assumptions
        assumptions, _, _ = load_wave_waivers_and_assumptions(
            svc.project_service, pid, ctx_w1.target_wave
        )
        assert [a.assumption_id for a in assumptions] == ["ha-real-brk06"]

        # 4. _visibility_vault.py reuses resolve_dv_entity_role (AI_PROVENANCE_SATELLITE & bv_sat_*)
        entities_page = list_vault_entities(svc.project_service, pid, wave_id=wid1)
        roles_by_name = {e.entity_name: e.dv_role for e in entities_page.items}
        assert roles_by_name["sat_order_ai"] == "sat_ai"
        assert roles_by_name["bv_sat_order_net"] == "sat"

        # 5. Managed constraints & score include FreshnessEnvelope & PageMeta facets
        c_resp = svc.get_vault_constraints(pid, wave_id=wid1)
        assert c_resp.freshness is not None
        assert c_resp.page is not None
        assert "kind" in c_resp.page.facets

        s_resp = svc.get_vault_score(pid, wave_id=wid1)
        assert s_resp.freshness is not None
        assert s_resp.page is not None
        assert s_resp.report.accepted_count >= 1
    finally:
        svc.close()


def test_jcs_matching_draft_resolution_and_guided_jargon_scrubbing(tmp_path: Path) -> None:
    svc, pid, wid1, actual_sid, actual_tid, _draft_w1, cert_w1, _ = _seed_managed_project(tmp_path)
    try:
        w1_ctx = load_vault_analysis_context(svc.project_service, svc.runtime_store, pid, wave_id=wid1)
        # Seed Wave 2 open-wave IR + DraftVaultIR + V8 verdict in runtime_store
        draft_w2, profiles_w2 = _build_sample_draft_and_profiles(
            wave_number=2, amount_type="INT32", source_id=actual_sid, table_id=actual_tid
        )
        draft_w2_l1, cert_w2, _ = run_l1_codemods(
            draft_w2, profiles=profiles_w2, locks=w1_ctx.locks, prior_ir=cert_w1
        )
        cert_w2 = attach_wave_delta(cert_w2, prior_ir=cert_w1, locks=w1_ctx.locks)
        cert_w2_sha = sha256_jcs(cert_w2.model_dump(mode="json"))

        view = svc.project_service.get_project_view(pid)
        meta = RevisionMetadata(actor="human", reason="wave 2")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-w2",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-002",
                        run_id="run-w2",
                        content_sha256=cert_w2_sha,
                        payload=cert_w2.model_dump(mode="json"),
                        metadata=meta,
                        deactivate_prior_active=True,
                    )
                ],
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-002",
                        active_vault_ir_rev_id="ir-w2",
                        certification_status="CERTIFIED",
                    )
                ],
                project_updates=ProjectHeadUpdate(active_vault_ir_rev_id="ir-w2"),
            )
        )

        # Save a STALE cegar_result (different certified_ir) first -> V8 must report STALE
        stale_draft, _ = _build_sample_draft_and_profiles(
            wave_number=2, amount_type="INT64", source_id=actual_sid, table_id=actual_tid
        )
        _, stale_cert, _ = run_l1_codemods(stale_draft, profiles=profiles_w2)
        stale_res = DVModelingResult(
            run_id="run-w2",
            status="CERTIFIED",
            next_action="READY_FOR_DOWNSTREAM",
            policy="balanced",
            attempts_used=1,
            draft_ir=stale_draft,
            certified_ir=stale_cert,
            v8_verdict=HorizonCriticVerdict(
                score=92,
                classification="REASONABLY_STABLE",
            ),
            wave_number=2,
        )
        svc.runtime_store.upsert_run_state(
            RunStateRecord(
                project_id=pid,
                run_id="run-w2",
                record_kind="run_state",
                seq=0,
                payload_json=RunStateResp(
                    run_id="run-w2",
                    project_id=pid,
                    step="step6",
                    status="COMPLETED",
                    policy="balanced",
                    phase="wave_certified",
                    attempt=1,
                    budget_turns_used=1,
                    budget_tokens_used=100,
                ).model_dump_json(),
                updated_at="2026-12-15T00:00:00Z",
            )
        )
        save_cegar_result(svc.runtime_store, pid, "run-w2", stale_res)

        stale_ctx = load_vault_analysis_context(
            svc.project_service, svc.runtime_store, pid, wave_id="wave-002", include_draft=True
        )
        # On OPEN Wave 2, locks come from prior sealed Wave 1
        assert stale_ctx.locks is not None
        assert stale_ctx.locks.wave_number == 1
        c_stale = svc.get_vault_constraints(pid, wave_id="wave-002")
        assert c_stale.report.horizon_summary.status == "STALE"

        # Mismatched draft fails closed with UNSIMULATABLE_STALE_DRAFT
        sim_stale = svc.simulate_vault_patches(
            pid,
            [
                PatchCandidateInput(
                    patch_id="p1",
                    ops=[
                        BucketAOperatorCall(
                            operator="WIDEN_TYPE_TO_DECIMAL",
                            sat_name="sat_order_core",
                            params={"target_column": "amount", "precision": "38", "scale": "10"},
                        )
                    ],
                )
            ],
            wave_id="wave-002",
        )
        assert sim_stale.status == "UNSIMULATABLE_STALE_DRAFT"

        # Now save matching cegar_result + newer attempt_snapshot seq=1 with matching draft_w2_l1
        v_rep = run_v1_to_v6_gates(cert_w2, stale_ctx.verifier_ctx, prover=None, include_v6b=True)
        matched_res = DVModelingResult(
            run_id="run-w2",
            status="CERTIFIED",
            next_action="READY_FOR_DOWNSTREAM",
            policy="balanced",
            attempts_used=1,
            draft_ir=stale_draft,
            certified_ir=cert_w2,
            verifier_report=v_rep,
            v8_verdict=HorizonCriticVerdict(
                score=94,
                classification="REASONABLY_STABLE",
            ),
            wave_number=2,
        )
        save_cegar_result(svc.runtime_store, pid, "run-w2", matched_res)
        svc.runtime_store.upsert_run_state(
            RunStateRecord(
                project_id=pid,
                run_id="run-w2",
                record_kind="attempt_snapshot",
                seq=1,
                payload_json=AttemptSnapshotSpec(
                    attempt=1,
                    ir_sha256=cert_w2_sha,
                    energy_e=0,
                    draft_ir=draft_w2_l1,
                ).model_dump_json(),
                updated_at="2026-12-15T00:01:00Z",
            )
        )

        c_matched = svc.get_vault_constraints(pid, wave_id="wave-002")
        assert c_matched.report.horizon_summary.status == "AVAILABLE"

        # simulate_managed_async succeeds using latest seq attempt_snapshot
        sim_ok = asyncio.run(
            svc.simulate_vault_patches_async(
                pid,
                [
                    PatchCandidateInput(
                        patch_id="p-widen",
                        ops=[
                            BucketAOperatorCall(
                                operator="WIDEN_TYPE_TO_DECIMAL",
                                sat_name="sat_order_core",
                                params={"target_column": "amount", "precision": "38", "scale": "10"},
                            )
                        ],
                    )
                ],
                wave_id="wave-002",
            )
        )
        assert sim_ok.status == "READY"
        assert sim_ok.results[0].status == "APPLIED_VERIFIED"

        # Guided UX jargon guard & plain_highlights enrichment
        assert FORBIDDEN_GUIDED_JARGON.search("CON-HUB-001") is not None
        guided = build_vault_guided_view(
            svc.project_service,
            svc.runtime_store,
            GuidedUxTranslator(),
            pid,
            run_id="run-w2",
        )
        assert any(
            h.startswith("Model quality score:") for h in guided.readiness_brief.plain_highlights
        )
        for h in guided.readiness_brief.plain_highlights:
            assert not contains_forbidden_jargon(h), f"Jargon leaked into highlight: {h}"
    finally:
        svc.close()


def test_guided_translator_scrubs_con_codes_in_risk_highlights() -> None:
    draft, profiles = _build_sample_draft_and_profiles(amount_type="INT32")
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)
    svc = VaultAnalysisService()
    from opendv.constraints import analyze_constraints
    from opendv.models.vault_signals import build_vault_signal_index
    from opendv.scoring import evaluate_model_score

    c_rep = analyze_constraints(cert_ir, profiles)
    # Inject a CON-HUB-001 code inside summary to verify sanitize_with_inline_glosses scrubs it
    scrubbed_findings = [
        f.model_copy(update={"summary": f"CON-HUB-001 triggered on {f.entity_name}: {f.summary}"})
        if f.kind == "RISK"
        else f
        for f in c_rep.findings
    ]
    c_rep = c_rep.model_copy(update={"findings": scrubbed_findings})
    s_rep = evaluate_model_score(
        cert_ir, build_vault_signal_index(cert_ir, profiles), c_rep
    )
    run_state = RunStateResp(
        run_id="r-1",
        project_id="proj-ctx",
        step="step6",
        status="COMPLETED",
        policy="balanced",
        phase="wave_certified",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
    )
    view = GuidedUxTranslator().translate_run_view(
        run_state,
        certified_ir=cert_ir,
        score_report=s_rep,
        constraints_report=c_rep,
    )
    assert any("schema lock-in check" in h for h in view.readiness_brief.plain_highlights)
    for h in view.readiness_brief.plain_highlights:
        assert not contains_forbidden_jargon(h)

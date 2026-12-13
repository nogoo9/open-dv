"""Tier-2 live-provider end-to-end user journey tests (`L-J1`..`L-J5`, ``agy`` default)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import docx
import duckdb
import httpx
import pytest
import yaml

from opendv.grounding.providers.fibo import FiboPackQueryAdapter
from opendv.models import (
    AddConcept,
    AddExternalMapping,
    ExternalMapping,
    FiboQueryReq,
    GroundingResponse,
    HoldAnswersReq,
    OntologyCommitReq,
    OntologyGroundReq,
    OpenDVError,
    ProjectInitReq,
    SourceAttachReq,
    WorkspaceSettings,
)
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode
from opendv.models.events import GroundingReceipt, ModelingProgressPayload, OcrPageReceipt
from opendv.models.grounding import GroundingPolicy
from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionsListResp,
    ProjectModelingDecision,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.policy import HarnessBudget
from opendv.models.project import EvolutionLockSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    GlossaryApproveReq,
    OntologyConstructReq,
)
from opendv.models.wire_dtos_vault import (
    StorageCompileReq,
    StorageTargetReq,
    VaultBuildReq,
    VaultRunPreviewResp,
)
from opendv.models.wire_dtos_visibility import OntologyAccountabilityPreviewReq
from opendv.parsing.redaction import is_ocr_driver_available
from opendv.service import OpenDVService
from opendv.service._glossary_store import get_staged_glossary_draft
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service._mcp_scout_tools import scout_read_document_pages, scout_view_page_image
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.bundles.exporter import export_project_bundle
from opendv.service.citations import resolve_citation
from opendv.service.workflows._containment_projection import get_or_compute_project_containment
from opendv.service.workflows._discovery_run_phases import should_trigger_phase_a
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.service.workflows._glossary_packets import build_bootstrap_packets
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._harness_factory import resolve_harness
from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas
from opendv.service.workflows._source_docs import (
    load_doc_pages_for_record,
    resolve_readable_source_path,
)
from opendv.service.workflows._vault_helpers import load_verifier_inputs
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from opendv.sources.profiler import profile_source_with_metadata
from opendv.storage.local_runner import SourceAttachment, materialize_duckdb_local
from opendv.verifier._v4_unstructured import verify_v4_unstructured
from opendv.verifier.l1_codemods import run_l1_codemods
from tests.api._api_test_helpers import wait_run_via_sse
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.live._harnesses import (
    external_mode1_argv,
    live_provider,
    pinned_models,
    require_verified_provider,
)
from tests.live._helpers import (
    CANARY_TOKEN,
    PUBLIC_AM,
    REPO_ROOT,
    assert_no_leaks,
    build_accountability_exclusions,
    cli_api_json,
    collect_staged_commit_ops,
    count_raw_vault_hub_rows,
    ensure_cached_dataset,
    event_logs_text,
    find_materialized_duckdb,
    grounding_receipts_for_run,
    profile_from_state,
    resolve_http_holds,
    resolve_svc_ontology_holds,
)
from tests.parity._v2_parity_helpers import (
    FIXTURE_TIMESTAMP,
    PDF_EXCEPTION_QUOTE,
    setup_isolated_env,
    snapshot_dir_mtimes,
)


def _f1(tp: int, fp: int, fn: int) -> float:
    denom = 2 * tp + fp + fn
    return (2.0 * tp / denom) if denom > 0 else 0.0


def _generate_docx_spec(path: Path) -> Path:
    doc = docx.Document()
    doc.add_heading("Institutional Stewardship & Custody Specification", level=1)
    doc.add_paragraph(
        "InstitutionalFiler entities file Form 13F holdings and must log any "
        "stewardship exception under custody governance rules."
    )
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Entity"
    tbl.cell(0, 1).text = "BusinessKey"
    tbl.cell(1, 0).text = "InstitutionalFiler"
    tbl.cell(1, 1).text = "filer_cik"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


async def _wait_stage1_job_http(
    client: httpx.AsyncClient, project_id: str, job_id: str, timeout: float = 20.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = (await client.get(f"/api/v1/projects/{project_id}/stage1/jobs")).json()
        job = next((j for j in snap.get("jobs", []) if j["job_id"] == job_id), None)
        if job is not None and job["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return dict(job)
        await asyncio.sleep(0.05)
    raise AssertionError(f"Stage 1 job {job_id} did not terminate within {timeout}s")


# ---------------------------------------------------------------------------
# L-J1: FIBO + Adversarial Sidecar + Stage 2 Accountability + Stage 3 Governance + Wave 2
# ---------------------------------------------------------------------------


@pytest.mark.live_provider
@pytest.mark.live_e2e
@pytest.mark.asyncio
async def test_live_e2e_j1_fibo_stage2_stage3_governance_and_wave2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-J1: public_am + adversarial sidecar -> Stage 2 -> Stage 3 balanced/decisions/preview -> Wave 2 -> .opendv.zip."""
    await require_verified_provider()
    harness = live_provider()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", CANARY_TOKEN)

    d6 = ensure_cached_dataset("D6_public_am_adversarial")
    d6_ws = env.ws / "d6"
    shutil.copytree(d6["public_am_dir"], d6_ws / "public_am")
    shutil.copy2(d6["adversarial_sidecar"], d6_ws / "adversarial_sidecar.csv")
    shutil.copy2(d6["adversarial_sqlite"], d6_ws / "adversarial_comments.sqlite")

    svc = env.make_service()
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                timeout_seconds=600,
                max_turns=30,
                max_tokens=800_000,
                model_overrides=pinned_models(harness),
            )
        )
        pid = "lj1-fibo-gov"
        proj = svc.init_project(
            ProjectInitReq(
                project_id=pid, domain_mode="fibo", domain_namespace="asset_management"
            )
        )
        svc.attach_source(
            pid,
            SourceAttachReq(
                kind="sqlite",
                uri_or_filename="d6/public_am/am_sec_treasury_ibor.sqlite",
                selected_tables=["issuers", "securities", "holdings_13f"],
                sidecar_paths=["d6/adversarial_sidecar.csv"],
            ),
        )
        svc.attach_source(
            pid,
            SourceAttachReq(
                kind="sqlite",
                uri_or_filename="d6/adversarial_comments.sqlite",
                sidecar_paths=["d6/adversarial_sidecar.csv"],
            ),
        )

        profs = profile_from_state(svc, pid)
        assert (
            should_trigger_phase_a(
                svc.project_service,
                pid,
                svc.get_project(pid).settings_snapshot,
                profs,
                {},
                [],
                FiboPackQueryAdapter(),
            )
            is False
        )

        g_resp = await svc.ground_ontology(
            OntologyGroundReq(
                project_id=pid,
                knowledge_source="auto",
                policy=GroundingPolicy(mode="agentic"),
            )
        )
        assert_no_leaks(g_resp.model_dump_json())
        all_cols = [c for t in g_resp.tables for c in t.columns]
        assert any(
            c.column_name == "cusip"
            and c.status == "MATCHED"
            and c.execution_mode_used == "symbolic_fast_path"
            for c in all_cols
        )
        assert any(
            c.column_name == "isin"
            and c.status == "MATCHED"
            and any(
                "InternationalSecuritiesIdentificationNumber" in ch.entry_id
                for ch in c.choices[:1]
            )
            for c in all_cols
        )

        # Stage 2 live discovery (domain_mode='fibo' skips Phase A glossary hold)
        run4 = await svc.start_ontology_construction(
            pid, OntologyConstructReq(discovery_mode="incremental_new")
        )
        await resolve_svc_ontology_holds(svc, pid, run4.run_id)
        assert_no_leaks(event_logs_text(svc, pid, run4.run_id))

        staged_ops, staged_ids = collect_staged_commit_ops(svc, pid, include_quarantined=True)
        assert staged_ops and staged_ids
        base_rev = svc.get_project(pid).active_ontology_rev_id or "genesis"
        exclusions = build_accountability_exclusions(
            svc, pid, staged_ops, base_revision_id=base_rev
        )
        commit_resp = svc.commit_ontology(
            pid,
            OntologyCommitReq(
                operations=staged_ops,
                base_revision_id=base_rev,
                rationale="L-J1 Stage 2 commit with 100% column accountability.",
                committed_proposal_ids=staged_ids,
                confirmed_exclusions=exclusions,
                waive_quarantine=True,
            ),
        )
        w1_rev_id = commit_resp.revision_id
        w1_ont = svc.get_ontology_bundle(pid).ontology
        if w1_ont.concepts and not any(c.external_mappings for c in w1_ont.concepts):
            c0 = w1_ont.concepts[0]
            hits = svc.fibo_qa(FiboQueryReq(query=c0.concept_name, top_k=1)).matches
            if hits:
                w1_rev_id = svc.commit_ontology(
                    pid,
                    OntologyCommitReq(
                        operations=[
                            AddExternalMapping(
                                concept_uri=c0.concept_uri,
                                mapping=ExternalMapping(
                                    standard_uri=hits[0].concept_uri,
                                    reference_pack_id="fibo-core",
                                    reference_pack_sha256="",
                                    mapping_type="skos:closeMatch",
                                    confidence=Decimal("0.7000"),
                                ),
                            )
                        ],
                        base_revision_id=w1_rev_id,
                        rationale="Attach FIBO external mapping for Wave-2 and SCEN-07 checks.",
                        waive_quarantine=True,
                    ),
                ).revision_id
                w1_ont = svc.get_ontology_bundle(pid).ontology

        # Stage 3: Explicit MODELING_DECISION + balanced run + telemetry + /preview + wave-seal pin
        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
                dec_r = await client.post(
                    f"/api/v1/projects/{pid}/decisions",
                    json=ModelingDecisionCreateReq(
                        title="Keep cusip as primary security natural business key",
                        custom_direction="Use cusip for hub_security and keep issuer_cik normalized.",
                        rationale="Matches Wave 1 institutional security alignment.",
                        risk_category="business_key",
                        scope_entities=["hub_security"],
                    ).model_dump(mode="json"),
                )
                assert dec_r.status_code == 201, dec_r.text
                created_dec = ProjectModelingDecision.model_validate(dec_r.json())
                dec_list_r = await client.get(f"/api/v1/projects/{pid}/decisions")
                assert dec_list_r.status_code == 200
                dec_list = ModelingDecisionsListResp.model_validate(dec_list_r.json())
                assert any(d.decision_id == created_dec.decision_id for d in dec_list.items)
                dec_art = svc.project_service.get_artifact(
                    pid, kind=ArtifactKind.MODELING_DECISION, key=created_dec.decision_id
                )

                r6 = await client.post(
                    f"/api/v1/projects/{pid}/runs", json={"policy": "balanced"}
                )
                assert r6.status_code == 202, r6.text
                rid6 = r6.json()["run_id"]
                await resolve_http_holds(client, pid, rid6, is_ontology=False)

                s6_events = svc.runtime_store.tail_run_events(pid, rid6, since_seq=0).events
                stage_updates = [
                    ev
                    for ev in s6_events
                    if ev.event_type == "STAGE_UPDATE"
                    and isinstance(ev.payload, dict)
                    and "item_kind" in ev.payload
                ]
                assert stage_updates, "Expected ModelingProgressPayload STAGE_UPDATE events"
                for ev in stage_updates:
                    ModelingProgressPayload.model_validate(ev.payload)

                prev_r = await client.get(f"/api/v1/projects/{pid}/runs/{rid6}/preview")
                assert prev_r.status_code == 200, prev_r.text
                preview = VaultRunPreviewResp.model_validate(prev_r.json())
                assert preview.is_preview is True
                assert preview.run_id == rid6

                seal_r = await client.post(f"/api/v1/projects/{pid}/waves/wave-1/seal")
                assert seal_r.status_code == 200, seal_r.text
                decision_pins = [
                    p.revision_id
                    for p in svc.project_service.list_wave_pins(pid, "wave-1")
                    if p.role == "modeling_decision"
                ]
                assert dec_art.revision_id in decision_pins

                vault_ir = svc.get_vault_ir(pid)
                assert len(vault_ir.hubs) >= 1
                lock_revs = list_all_project_artifacts(
                    svc.project_service,
                    pid,
                    kind=ArtifactKind.EVOLUTION_LOCK,
                    include_payload=True,
                )
                assert lock_revs
                w1_lock = EvolutionLockSpec.model_validate(lock_revs[-1].payload)

                # Wave 2 OverlayKnowledgeSource reuse + EvolutionLock + PII BK exclusion
                for kind, fname in (
                    ("parquet", "wave2_eu_custody_lei_and_drift.parquet"),
                    ("csv", "wave2_ambiguous_otc_collateral.csv"),
                    ("csv", "prime_allocations_w2.csv"),
                ):
                    svc.attach_source(
                        pid,
                        SourceAttachReq(kind=kind, uri_or_filename=f"d6/public_am/{fname}"),
                    )
                w2_gnd_r = await client.post(
                    "/api/v1/ontology/ground",
                    json={"project_id": pid, "policy": {"mode": "agentic"}},
                )
                assert w2_gnd_r.status_code == 200, w2_gnd_r.text
                w2_resp = GroundingResponse.model_validate(w2_gnd_r.json())
                assert_no_leaks(w2_gnd_r.text, w2_resp.model_dump_json())
                assert any(
                    ch.origin_kind == "project_graph_a"
                    for t in w2_resp.tables
                    for c in t.columns
                    for ch in c.choices
                ) or any(
                    a.origin_kind == "project_graph_a"
                    for t in w2_resp.tables
                    for a in t.inferred_table_anchors
                )

                _, loaded_profs = load_source_profiles_for_wave(svc.project_service, pid)
                t_profiles = [tp for prof in loaded_profs for tp in prof.tables]
                t_id_map: dict[str, str] = {}
                for tp in t_profiles:
                    t_id_map[tp.table_id] = tp.table_id
                    t_id_map.setdefault(tp.table_name, tp.table_id)
                rcpt_map = {
                    rc.receipt_id: rc
                    for row in list_all_project_artifacts(
                        svc.project_service,
                        pid,
                        kind=ArtifactKind.GROUNDING_RECEIPT,
                        include_payload=True,
                    )
                    if row.payload is not None
                    and (rc := GroundingReceipt.model_validate(row.payload)).provenance
                    == "server_verified"
                }
                w2_proj = project_grounding_to_deltas(
                    w2_resp,
                    table_profiles=t_profiles,
                    existing_ontology=w1_ont,
                    table_id_map=t_id_map,
                    receipts_by_id=rcpt_map,
                    evolution_locks=[w1_lock],
                )
                for op in w2_proj.suggested_deltas:
                    if op.op_type == "AddConcept":
                        for attr in op.attributes:
                            if "aba" in attr.name.lower() or "tax" in attr.name.lower():
                                assert attr.is_business_key is False
                compile_and_apply_deltas(
                    w1_ont,
                    w2_proj.suggested_deltas,
                    actor="agent",
                    locks=[w1_lock],
                    matcher=svc.matcher,
                    receipts_by_id=rcpt_map,
                )

        # .opendv.zip SCEN-07 imported_unverified + quarantine isolation
        bundle_path = tmp_path / f"{pid}.opendv.zip"
        export_project_bundle(
            svc.project_service, svc.runtime_store, pid, bundle_path, mode="core_project_state"
        )
        imp_ws = tmp_path / "imp_ws"
        imp_ws.mkdir(parents=True, exist_ok=True)
        imp_svc = OpenDVService(imp_ws, state_dir=tmp_path / "imp_state")
        try:
            imp_rep = imp_svc.import_bundle(
                bundle_path, conflict="fail", enforce_workspace_containment=False
            )
            imp_rows = list_all_project_artifacts(
                imp_svc.project_service,
                imp_rep.project_id,
                kind=ArtifactKind.GROUNDING_RECEIPT,
                include_payload=True,
            )
            for row in imp_rows:
                assert GroundingReceipt.model_validate(row.payload).provenance == "imported_unverified"
            imp_cur_rev = imp_svc.get_project(imp_rep.project_id).active_ontology_rev_id or "genesis"
            imp_exclusions = build_accountability_exclusions(
                imp_svc,
                imp_rep.project_id,
                [
                    AddConcept(
                        concept_uri="urn:asset_management:QuarantinedCheck",
                        concept_name="QuarantinedCheck",
                        description="Must fail closed without evidence or waiver.",
                        key_authority_tier="TIER_3_LOCAL_SCOPED",
                    )
                ],
                base_revision_id=imp_cur_rev,
            )
            with pytest.raises(OpenDVError) as q_exc:
                imp_svc.commit_ontology(
                    imp_rep.project_id,
                    OntologyCommitReq(
                        operations=[
                            AddConcept(
                                concept_uri="urn:asset_management:QuarantinedCheck",
                                concept_name="QuarantinedCheck",
                                description="Must fail closed without evidence or waiver.",
                                key_authority_tier="TIER_3_LOCAL_SCOPED",
                            )
                        ],
                        base_revision_id=imp_cur_rev,
                        confirmed_exclusions=imp_exclusions,
                        rationale="Verify SCEN-07 fail-closed quarantine.",
                    ),
                )
            assert q_exc.value.error_code == ErrorCode.UNGROUNDED_CANDIDATE_QUARANTINED
        finally:
            imp_svc.close()
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


# ---------------------------------------------------------------------------
# L-J2: Northwind Zero-FK Arbitrary Accountability & Tentative r8
# ---------------------------------------------------------------------------


@pytest.mark.live_provider
@pytest.mark.live_e2e
@pytest.mark.asyncio
async def test_live_e2e_j2_northwind_arbitrary_accountability_and_r8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-J2: Northwind zero-FK reject/redraft -> edit/approve -> tentative r8 + 100% accountability -> DuckDB."""
    await require_verified_provider()
    harness = live_provider()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", CANARY_TOKEN)

    d1 = ensure_cached_dataset("D1_northwind")
    d1_ws = env.ws / "d1"
    d1_ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d1["zero_fk"], d1_ws / "northwind_zero_fk.sqlite")
    oracle = json.loads(d1["oracle"].read_text(encoding="utf-8"))

    svc = env.make_service()
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                timeout_seconds=900,
                max_turns=35,
                max_tokens=800_000,
                model_overrides=pinned_models(harness),
            )
        )
        pid = "lj2-northwind"
        svc.init_project(
            ProjectInitReq(
                project_id=pid, domain_mode="arbitrary", domain_namespace="northwind"
            )
        )
        svc.attach_source(
            pid,
            SourceAttachReq(kind="sqlite", uri_or_filename="d1/northwind_zero_fk.sqlite"),
        )

        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
                r4 = await client.post(
                    f"/api/v1/projects/{pid}/ontology/construct",
                    json={"discovery_mode": "incremental_new"},
                )
                assert r4.status_code == 202, r4.text
                rid4 = r4.json()["run_id"]
                await wait_run_via_sse(
                    client, f"/api/v1/projects/{pid}/ontology/runs/{rid4}/events"
                )
                run4 = (await client.get(f"/api/v1/projects/{pid}/ontology/runs/{rid4}")).json()
                assert run4["status"] == "HOLD_CHECKPOINTED", run4
                assert (
                    svc.project_service.list_artifacts(
                        pid, kind=ArtifactKind.GROUNDING_RECEIPT
                    ).items
                    == []
                )

                draft_1 = get_staged_glossary_draft(svc.project_service, pid)
                assert draft_1 is not None
                rej_r = await client.post(
                    f"/api/v1/projects/{pid}/ontology/glossary/reject",
                    json={
                        "expected_draft_sha256": draft_1.draft_sha256,
                        "feedback": "Ensure Order Details, Categories, Regions, and Employees ReportsTo are covered.",
                    },
                )
                assert rej_r.status_code == 200, rej_r.text

                boot_r = await client.post(
                    f"/api/v1/projects/{pid}/ontology/glossary/bootstrap",
                    json={"mode": "cold_start"},
                )
                assert boot_r.status_code == 200, boot_r.text
                redraft = boot_r.json()
                assert len(svc.list_runs(pid, step="step4")) == 1

                doc = yaml.safe_load(redraft["draft_glossary_yaml"])
                terms = doc.setdefault("terms", {})
                existing_aliases = {
                    str(a).strip().lower()
                    for v in terms.values()
                    if isinstance(v, dict)
                    for a in (v.get("aliases") or [])
                }
                for key, label, defn, aliases in (
                    (
                        "order_detail",
                        "Order Detail",
                        "Line item quantity and unit price for a customer sales order.",
                        ["Order Details"],
                    ),
                    (
                        "category",
                        "Product Category",
                        "Merchandising category classification code.",
                        ["Categories", "CategoryID"],
                    ),
                    (
                        "region",
                        "Sales Region",
                        "Geographic sales territory region.",
                        ["Regions", "RegionID"],
                    ),
                ):
                    if aliases[0].lower() not in existing_aliases:
                        terms.setdefault(
                            key,
                            {
                                "label": label,
                                "definition": defn,
                                "aliases": aliases,
                                "kind": "entity" if key == "order_detail" else "code",
                            },
                        )
                edited_yaml = yaml.safe_dump(doc, sort_keys=False)

                app_r = await client.post(
                    f"/api/v1/projects/{pid}/ontology/glossary/approve",
                    json={
                        "draft_yaml": edited_yaml,
                        "expected_draft_sha256": redraft["draft_sha256"],
                        "approved_by": "uat_steward",
                    },
                )
                assert app_r.status_code == 202, app_r.text
                resumed_id = app_r.json().get("resumed_run_id") or rid4
                await resolve_http_holds(client, pid, resumed_id, is_ontology=True)

        assert_no_leaks(event_logs_text(svc, pid, rid4))
        rcpts = grounding_receipts_for_run(svc, pid, rid4)
        assert len(rcpts) >= 1
        assert all(r["provenance"] == "server_verified" for r in rcpts)
        assert all(r["knowledge_source_kind"] == "pinned_glossary" for r in rcpts)
        assert all("edmcouncil.org/fibo" not in r["standard_uri"] for r in rcpts)

        profs = profile_from_state(svc, pid)
        id_to_tname = {t.table_id: t.table_name for p in profs for t in p.tables}
        gold_fks = {
            (fk["left_table"], fk["left_col"], fk["right_table"], fk["right_col"])
            for fk in oracle["foreign_keys"]
        }
        pred_fks = {
            (
                id_to_tname[o.left_table_id],
                o.left_col,
                id_to_tname[o.right_table_id],
                o.right_col,
            )
            for p in profs
            for o in p.pk_containment_overlaps
            if o.confidence_tier != "LOW_SUPPRESSED"
        }
        fk_f1 = _f1(
            len(pred_fks & gold_fks), len(pred_fks - gold_fks), len(gold_fks - pred_fks)
        )
        assert fk_f1 >= 0.85, f"D1 FK F1={fk_f1:.3f}"
        assert any(
            o.edge_kind == "self_table_hierarchy"
            and id_to_tname[o.left_table_id] == "Employees"
            and o.left_col == "ReportsTo"
            for p in profs
            for o in p.pk_containment_overlaps
        )

        # Confirm any tentative r8 candidates + verify 100% column accountability gate
        acc_before = svc.get_ontology_accountability(pid)
        assert acc_before.total_columns > 0
        staged_ops, staged_ids = collect_staged_commit_ops(svc, pid, include_tentative=True)
        assert len(staged_ids) >= 1 and staged_ops
        assert any(op.op_type == "AddEnumeration" for op in staged_ops)
        assert any(
            op.op_type == "AddRelationship" and op.relationship.target_link.startswith("hal_")
            for op in staged_ops
        )
        base_rev = svc.get_project(pid).active_ontology_rev_id or "genesis"
        preview_no_excl = svc.preview_ontology_accountability(
            pid,
            OntologyAccountabilityPreviewReq(
                base_revision_id=base_rev,
                operations=staged_ops,
            ),
        )
        if not preview_no_excl.commit_allowed:
            with pytest.raises(OpenDVError) as acc_exc:
                svc.commit_ontology(
                    pid,
                    OntologyCommitReq(
                        operations=staged_ops,
                        base_revision_id=base_rev,
                        rationale="Should block before column accountability exclusions.",
                        committed_proposal_ids=staged_ids,
                    ),
                )
            assert acc_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

        exclusions = build_accountability_exclusions(
            svc, pid, staged_ops, base_revision_id=base_rev
        )
        svc.commit_ontology(
            pid,
            OntologyCommitReq(
                operations=staged_ops,
                base_revision_id=base_rev,
                rationale="L-J2 Step 5 commit with tentative confirmation and 100% accountability.",
                committed_proposal_ids=staged_ids,
                confirmed_exclusions=exclusions,
            ),
        )
        assert svc.get_ontology_accountability(pid).commit_allowed is True

        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
                r6 = await client.post(f"/api/v1/projects/{pid}/runs", json={"policy": "fast"})
                assert r6.status_code == 202, r6.text
                rid6 = r6.json()["run_id"]
                await client.post(
                    f"/api/v1/projects/{pid}/runs/{rid6}/control",
                    json={
                        "action": "raise-budget",
                        "extra_tokens": 300_000,
                        "extra_timeout_seconds": 300,
                    },
                )
                await resolve_http_holds(client, pid, rid6, is_ontology=False)

        svc.compile_target(pid, StorageCompileReq(target_id="duckdb_local"))
        mig = svc.migrate_target(pid, StorageTargetReq(target_id="duckdb_local"))
        assert mig.verified is True and mig.rows_loaded >= 1
        assert count_raw_vault_hub_rows(env.opendv_home, pid) >= 1

        db_path = find_materialized_duckdb(env.opendv_home, pid)
        dconn = duckdb.connect(str(db_path), read_only=True)
        try:
            bronze_od_cnt = int(
                dconn.execute('SELECT COUNT(*) FROM bronze."bronze_Order Details"').fetchone()[0]
            )
            assert bronze_od_cnt >= 1
            od_vault_tbls = [
                (r[0], r[1])
                for r in dconn.execute(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema IN ('raw_vault', 'main') "
                    "AND lower(table_name) LIKE '%order_detail%'"
                ).fetchall()
            ]
            assert od_vault_tbls
            for sch, tbl in od_vault_tbls:
                assert (
                    int(dconn.execute(f'SELECT COUNT(*) FROM "{sch}"."{tbl}"').fetchone()[0]) >= 1
                )
        finally:
            dconn.close()
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


# ---------------------------------------------------------------------------
# L-J3: Stage 1 Upload/OCR Queue, Catalog, Unstructured Citations & Gate V4
# ---------------------------------------------------------------------------


@pytest.mark.live_provider
@pytest.mark.live_e2e
@pytest.mark.asyncio
async def test_live_e2e_j3_stage1_queue_ocr_and_unstructured_gate_v4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-J3: Multi-file Stage 1 upload queue + /evidence/catalog + OCR + DOCX citation -> Gate V4."""
    await require_verified_provider()
    harness = live_provider()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    host_before = snapshot_dir_mtimes(env.host_local_opendv)

    pub_dir = env.ws / "public_am"
    pub_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = pub_dir / "am_custody_and_voting_guide.pdf"
    sqlite_path = pub_dir / "am_sec_treasury_ibor.sqlite"
    shutil.copy2(PUBLIC_AM / "am_custody_and_voting_guide.pdf", pdf_path)
    shutil.copy2(PUBLIC_AM / "am_sec_treasury_ibor.sqlite", sqlite_path)
    docx_path = _generate_docx_spec(pub_dir / "custody_stewardship_spec.docx")

    svc = env.make_service(harness=None)
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                secret_backend="user_state_file",
                cegar_policy="fast",
                timeout_seconds=360,
                model_overrides=pinned_models(harness),
                updated_at=FIXTURE_TIMESTAMP,
            )
        )
        pid = "lj3-stage1-v4"
        proj = svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="asset_management"))
        initial_rev = proj.active_ontology_rev_id or "genesis"

        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=300.0) as client:
                up_jobs: list[dict[str, Any]] = []
                for fpath, kind in (
                    (pdf_path, "pdf"),
                    (docx_path, "docx"),
                ):
                    with fpath.open("rb") as fh:
                        r_up = await client.post(
                            f"/api/v1/projects/{pid}/stage1/upload",
                            files={"file": (fpath.name, fh, "application/octet-stream")},
                            data={"kind": kind},
                        )
                    assert r_up.status_code == 202, r_up.text
                    up_jobs.append(r_up.json())
                for j in up_jobs:
                    term = await _wait_stage1_job_http(client, pid, j["job_id"])
                    assert term["status"] == "COMPLETED", term

                sql_src = svc.attach_source(
                    pid,
                    SourceAttachReq(
                        kind="sqlite",
                        uri_or_filename=str(sqlite_path),
                        selected_tables=["institutional_filers"],
                    ),
                )
                cat_r = await client.get(f"/api/v1/projects/{pid}/evidence/catalog")
                assert cat_r.status_code == 200, cat_r.text
                cat = cat_r.json()
                assert cat["counts"]["total_docs"] == 2
                assert cat["counts"]["total_tables"] >= 1
                assert cat["counts"]["needs_ocr_docs"] >= 1
                doc_items = {
                    k: it
                    for it in cat["items"]
                    if it["entry_kind"] == "document"
                    for k in (it["title"], Path(it["source_name"]).name)
                }
                pdf_sid = doc_items["am_custody_and_voting_guide.pdf"]["source_id"]
                docx_sid = doc_items["custody_stewardship_spec.docx"]["source_id"]

                broker_ctx = BrokerToolContext(
                    project_id=pid,
                    run_id="lj3-scout",
                    project_service=svc.project_service,
                    runtime_store=svc.runtime_store,
                    parsing_service=svc.parsing,
                    source_path_resolver=lambda p_id, d_id: resolve_readable_source_path(
                        svc.project_service,
                        env.ws,
                        p_id,
                        next(
                            s
                            for s in svc.project_service.get_project_view(p_id).sources
                            if s.source_id == d_id
                        ),
                    ),
                )
                views = scout_read_document_pages(broker_ctx, pdf_sid, 1, 5)
                assert views[3].is_scanned is True and views[3].scan_approved is False
                assert PDF_EXCEPTION_QUOTE in views[4].masked_text
                with pytest.raises(OpenDVError) as exc_scan:
                    scout_view_page_image(broker_ctx, pdf_sid, 4)
                assert exc_scan.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

                if is_ocr_driver_available():
                    r_ocr = await client.post(
                        f"/api/v1/projects/{pid}/stage1/ocr",
                        json={
                            "source_id": pdf_sid,
                            "page_numbers": [4],
                            "rationale": "L-J3 approved scanned page 4 OCR extraction.",
                        },
                    )
                    assert r_ocr.status_code == 202, r_ocr.text
                    ocr_term = await _wait_stage1_job_http(client, pid, r_ocr.json()["job_id"])
                    assert ocr_term["status"] == "COMPLETED", ocr_term
                    ocr_arts = list_all_project_artifacts(
                        svc.project_service,
                        pid,
                        kind=ArtifactKind.OCR_RECEIPT,
                        include_payload=True,
                    )
                    assert any(
                        OcrPageReceipt.model_validate(a.payload).page_number == 4
                        for a in ocr_arts
                        if a.payload is not None
                    )
                else:
                    r_ocr_blk = await client.post(
                        f"/api/v1/projects/{pid}/stage1/ocr",
                        json={
                            "source_id": pdf_sid,
                            "page_numbers": [4],
                            "rationale": "Verify DRIVER_MISSING when pytesseract is absent.",
                        },
                    )
                    assert r_ocr_blk.status_code in (400, 422, 424, 501), r_ocr_blk.text
                    cli_env = env.subprocess_env()
                    app_res = cli_api_json(
                        [
                            "--api-url",
                            base_url,
                            "source",
                            "approve-scan",
                            "--project",
                            pid,
                            "--doc",
                            pdf_sid,
                            "--pages",
                            "4",
                            "--rationale",
                            "L-J3 steward approved page 4 scan.",
                        ],
                        env=cli_env,
                    )
                    assert app_res["ok"] is True

        assert svc.get_document_map(pid, pdf_sid).approved_scan_pages == [4]
        p4_view = svc.get_document_pages(pid, pdf_sid, page_start=4, page_end=4)[0]
        assert p4_view.scan_approved is True

        pdf_summary = next(
            s for s in svc.project_service.get_project_view(pid).sources if s.source_id == pdf_sid
        )
        pdf_dmap = svc.get_document_map(pid, pdf_sid)
        pdf_pages = load_doc_pages_for_record(
            svc.project_service,
            env.ws,
            pid,
            pdf_sid,
            pdf_summary,
            pdf_dmap,
            parsing_service=svc.parsing,
        )
        assert pdf_pages is not None
        cit_pdf = resolve_citation(
            CitationResolveReq(
                doc_id=pdf_sid,
                page_number=5,
                verbatim_quote=PDF_EXCEPTION_QUOTE,
                occurrence=2,
            ),
            parsed_pages=pdf_pages,
            document_map=pdf_dmap,
        )
        assert cit_pdf.matched is True and cit_pdf.source_kind == "canonical_text"

        docx_quote = "InstitutionalFiler entities file Form 13F holdings"
        cit_docx = svc.resolve_citation_span(
            pid,
            CitationResolveReq(
                doc_id=docx_sid, page_number=1, verbatim_quote=docx_quote, occurrence=1
            ),
        )
        assert cit_docx.matched is True

        gnd_resp = await svc.discovery.ground_ontology(
            OntologyGroundReq(project_id=pid, policy=GroundingPolicy(mode="agentic"))
        )
        assert len(gnd_resp.tables) == 1
        assert REDACTED_LEAK_RE.search(gnd_resp.model_dump_json()) is None

        s4_run = await svc.start_ontology_construction(
            pid,
            OntologyConstructReq(
                discovery_mode="incremental_new",
                hint="Model InstitutionalFiler (institutional_filers.filer_cik) concisely.",
            ),
        )
        await resolve_svc_ontology_holds(svc, pid, s4_run.run_id)
        assert svc.get_project(pid).active_ontology_rev_id == initial_rev

        filer_op = AddConcept.model_validate(
            {
                "op_id": "op_live_filer",
                "op_type": "AddConcept",
                "concept_uri": "urn:asset_management:InstitutionalFiler",
                "concept_name": "InstitutionalFiler",
                "description": "SEC 13F institutional investment manager keyed by filer_cik.",
                "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
                "table_bindings": [
                    {
                        "source_id": sql_src.source_id,
                        "table_id": f"{sql_src.source_id}:institutional_filers",
                        "col_name": "filer_cik",
                    }
                ],
                "source_citations": [
                    {
                        "doc_id": pdf_sid,
                        "page_number": 5,
                        "verbatim_quote": PDF_EXCEPTION_QUOTE,
                        "occurrence": 2,
                        "char_start": cit_pdf.char_start,
                        "char_end": cit_pdf.char_end,
                        "content_sha256": cit_pdf.resolved_sha256,
                    },
                    {
                        "doc_id": docx_sid,
                        "page_number": 1,
                        "verbatim_quote": docx_quote,
                        "occurrence": 1,
                        "char_start": cit_docx.char_start,
                        "char_end": cit_docx.char_end,
                        "content_sha256": cit_docx.resolved_sha256,
                    },
                ],
                "rationale": "Bind InstitutionalFiler to institutional_filers.filer_cik",
            }
        )
        exclusions = build_accountability_exclusions(
            svc, pid, [filer_op], base_revision_id=initial_rev
        )
        svc.commit_ontology(
            pid,
            OntologyCommitReq(
                base_revision_id=initial_rev,
                rationale="L-J3 grounded InstitutionalFiler commit.",
                low_confidence_grounding_waiver=True,
                grounding_rationale="Grounded against SQLite institutional_filers, PDF p5 occ2, and DOCX spec.",
                waive_quarantine=True,
                operations=[filer_op],
                confirmed_exclusions=exclusions,
            ),
        )

        s6_run = await svc.build_vault(pid, VaultBuildReq(policy="fast"))
        for _ in range(3):
            if s6_run.status != "HOLD_CHECKPOINTED":
                break
            answers6 = {
                q.question_id: (
                    q.recommended_answer
                    or (q.options[0].option_id if q.options else "filer_cik")
                )
                for q in s6_run.pending_questions
            }
            s6_run = await svc.submit_vault_decisions(
                pid, s6_run.run_id, HoldAnswersReq(answers=answers6)
            )
        assert s6_run.status in {"COMPLETED", "CERTIFIED_FAST"}
        assert len(svc.get_vault_ir(pid).hubs) >= 1
        assert svc.verify_vault(pid).passed is True

        # Gate V4 unstructured verification with PDF p5 occ2 + DOCX citations
        _, _, _, _, _, _, v4_ctx = load_verifier_inputs(
            svc.project_service, svc.runtime_store, env.ws, pid
        )
        assert set(v4_ctx.parsed_doc_pages[pdf_sid].keys()) == {1, 2, 3, 4, 5, 6}
        prov_attrs = [
            DraftField(name="extractor_version", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            DraftField(name="prompt_or_rule_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            DraftField(
                name="confidence_score",
                logical_type=DecimalType(precision=5, scale=4),
                nullable=False,
                is_pii=False,
            ),
            DraftField(name="review_status", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            DraftField(name="citation_span", logical_type="JSON_DOCUMENT", nullable=False, is_pii=False),
            DraftField(name="source_doc_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ]
        pdf_binding = DraftSourceBinding(
            source_id=pdf_sid,
            table_id=f"{pdf_sid}:page_5",
            col_mappings={},
            doc_citations=[
                DocumentCitationRef(
                    doc_id=pdf_sid,
                    page_number=5,
                    verbatim_quote=PDF_EXCEPTION_QUOTE,
                    occurrence=2,
                    char_start=cit_pdf.char_start,
                    char_end=cit_pdf.char_end,
                    content_sha256=cit_pdf.resolved_sha256,
                ),
            ],
        )
        docx_binding = DraftSourceBinding(
            source_id=docx_sid,
            table_id=f"{docx_sid}:page_1",
            col_mappings={},
            doc_citations=[
                DocumentCitationRef(
                    doc_id=docx_sid,
                    page_number=1,
                    verbatim_quote=docx_quote,
                    occurrence=1,
                    char_start=cit_docx.char_start,
                    char_end=cit_docx.char_end,
                    content_sha256=cit_docx.resolved_sha256,
                ),
            ],
        )
        cit_draft = DraftVaultIR(
            project_id=pid,
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_filer",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=f"{pdf_sid}:page_5",
                            col_name="filer_cik",
                            source_id=pdf_sid,
                            key_tier="TIER_1_GLOBAL_STANDARD",
                            bkcc_value="SEC_CIK",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=pdf_sid,
                            table_id=f"{pdf_sid}:page_5",
                            col_mappings={"filer_cik": "filer_cik"},
                        )
                    ],
                ),
                DraftHubSpec(
                    hub_name="hub_exception",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=f"{docx_sid}:page_1",
                            col_name="exception_id",
                            source_id=docx_sid,
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            bkcc_value="DOC",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=docx_sid,
                            table_id=f"{docx_sid}:page_1",
                            col_mappings={"exception_id": "exception_id"},
                        )
                    ],
                ),
            ],
            links=[
                DraftLinkSpec(
                    link_name="lnk_filer_exception",
                    link_kind="UNSTRUCTURED_EXTRACTION_LINK",
                    participants=[
                        LinkParticipantSpec(
                            hub_name="hub_filer",
                            role_name="filer",
                            fk_col_name="hk_filer",
                            source_col_names=["filer_cik"],
                        ),
                        LinkParticipantSpec(
                            hub_name="hub_exception",
                            role_name="exception",
                            fk_col_name="hk_exception",
                            source_col_names=["exception_id"],
                        ),
                    ],
                    source_bindings=[pdf_binding, docx_binding],
                )
            ],
            satellites=[
                DraftSatelliteSpec(
                    sat_name="sat_filer_exception_prov",
                    parent_name="lnk_filer_exception",
                    sat_kind="AI_PROVENANCE_SATELLITE",
                    attributes=prov_attrs,
                    source_bindings=[pdf_binding, docx_binding],
                )
            ],
            column_triage=[
                ColumnTriageEntry(
                    table_id=f"{pdf_sid}:page_5",
                    col_name="filer_cik",
                    disposition="MODELED",
                    target_ref="hub_filer",
                ),
                ColumnTriageEntry(
                    table_id=f"{docx_sid}:page_1",
                    col_name="exception_id",
                    disposition="MODELED",
                    target_ref="hub_exception",
                ),
                ColumnTriageEntry(
                    table_id=f"{pdf_sid}:page_5",
                    col_name="clause_text",
                    disposition="MODELED",
                    target_ref="lnk_filer_exception",
                ),
            ],
        )
        _, cert_v4, _ = run_l1_codemods(cit_draft)
        assert verify_v4_unstructured(cert_v4, v4_ctx) == []
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == host_before


# ---------------------------------------------------------------------------
# L-J4: Mode-1 External Agent + Bundled Skills Export on TPC-DS
# ---------------------------------------------------------------------------


@pytest.mark.live_provider
@pytest.mark.live_e2e
def test_live_e2e_j4_mode1_external_agent_and_bundled_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-J4: External agent + `opendv skills export` (4 bundled skills) on TPC-DS -> CERTIFIED_FAST + DuckDB."""
    binary = asyncio.run(require_verified_provider())
    assert binary is not None, "L-J4 requires CLI harness ('agy' or 'claude-cli')"

    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)

    d4 = ensure_cached_dataset("D4_tpcds")
    slice_db = env.ws / "tpcds_slice.duckdb"
    src_conn = duckdb.connect(str(d4["duckdb"]), read_only=True)
    dst_conn = duckdb.connect(str(slice_db))
    try:
        dst_conn.execute(f"ATTACH '{d4['duckdb'].as_posix()}' AS src_tpcds (READ_ONLY)")
        dst_conn.execute(
            """
            CREATE TABLE store (
                s_store_sk INTEGER PRIMARY KEY,
                s_store_id VARCHAR,
                s_store_name VARCHAR
            );
            INSERT INTO store SELECT s_store_sk, s_store_id, s_store_name FROM src_tpcds.store;

            CREATE TABLE item (
                i_item_sk INTEGER PRIMARY KEY,
                i_item_id VARCHAR,
                i_item_desc VARCHAR
            );
            INSERT INTO item SELECT i_item_sk, i_item_id, i_item_desc FROM src_tpcds.item LIMIT 200;

            CREATE TABLE warehouse (
                w_warehouse_sk INTEGER PRIMARY KEY,
                w_warehouse_id VARCHAR,
                w_warehouse_name VARCHAR
            );
            INSERT INTO warehouse SELECT w_warehouse_sk, w_warehouse_id, w_warehouse_name FROM src_tpcds.warehouse;

            CREATE TABLE store_sales (
                ss_item_sk INTEGER NOT NULL,
                ss_ticket_number BIGINT NOT NULL,
                ss_store_sk INTEGER,
                ss_quantity INTEGER,
                ss_net_paid DECIMAL(7,2),
                PRIMARY KEY (ss_item_sk, ss_ticket_number)
            );
            INSERT INTO store_sales
            SELECT ss_item_sk, ss_ticket_number, ss_store_sk, ss_quantity, ss_net_paid
            FROM src_tpcds.store_sales
            WHERE ss_item_sk IN (SELECT i_item_sk FROM item)
            LIMIT 200;

            CREATE TABLE inventory (
                inv_date_sk INTEGER NOT NULL,
                inv_item_sk INTEGER NOT NULL,
                inv_warehouse_sk INTEGER NOT NULL,
                inv_quantity_on_hand INTEGER,
                PRIMARY KEY (inv_date_sk, inv_item_sk, inv_warehouse_sk)
            );
            INSERT INTO inventory
            SELECT inv_date_sk, inv_item_sk, inv_warehouse_sk, inv_quantity_on_hand
            FROM src_tpcds.inventory
            WHERE inv_item_sk IN (SELECT i_item_sk FROM item)
            LIMIT 200;
            """
        )
    finally:
        src_conn.close()
        dst_conn.close()

    # Export all 4 bundled public skills via `opendv skills export`
    exp_res = cli_api_json(
        ["skills", "export", "--dir", str(env.ws / ".agents" / "skills")],
        env=env.subprocess_env(),
    )
    assert exp_res["ok"] is True
    for skill_name in (
        "data-vault-2-modeling",
        "opendv-grounding",
        "opendv-modeling",
        "opendv-parsing",
    ):
        assert (env.ws / ".agents" / "skills" / skill_name / "SKILL.md").is_file()

    out_dir = env.ws / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    opendv_dir = env.ws / ".opendv"
    if opendv_dir.exists():
        shutil.rmtree(opendv_dir)

    child_env = {**os.environ, "OPENDV_TEST_CANARY": CANARY_TOKEN}
    for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENDV_HOME"):
        child_env.pop(key, None)

    opendv_cmd = f'"{sys.executable}" -m opendv.cli.main --json'
    prompt1 = (
        f"Work only inside {env.ws}. Read .agents/skills/opendv-grounding/SKILL.md. "
        f"Drive Mode-1 grounding Steps 1-5 using `{opendv_cmd} ...` on duckdb:tpcds_slice.duckdb "
        "(do NOT create .opendv/ or call `opendv project init`). "
        "Run in sequence writing files into out/: "
        "1) `model profile --source duckdb:tpcds_slice.duckdb --out out/profile_bundle.json`, "
        "2) `ontology spec --part glossary` and `ontology spec --part packets`, "
        "3) `ontology glossary --action emit-packet --profile out/profile_bundle.json --mode cold_start --out out/packets.json`, "
        "author `out/draft_glossary.yaml`, run `ontology glossary --action validate --draft-in out/draft_glossary.yaml --profile out/profile_bundle.json`, "
        "then `ontology glossary --action approve --draft-in out/draft_glossary.yaml --approved-by steward --out out/glossary.yaml`, "
        "4) `ontology ground --profile out/profile_bundle.json --glossary out/glossary.yaml --knowledge-source auto --emit-rerank-packets out/rerank_pkts.json`, "
        "author `out/rerank_res.json`, then `ontology ground --profile out/profile_bundle.json --glossary out/glossary.yaml --knowledge-source auto --rerank-results out/rerank_res.json --out out/grounding_resp.json`, "
        "5) `ontology project --grounding out/grounding_resp.json --profile out/profile_bundle.json --glossary out/glossary.yaml --out out/graph_a.yaml`. "
        "Stop once `out/graph_a.yaml` is written."
    )
    proc1 = subprocess.run(
        external_mode1_argv(binary, str(env.ws), prompt1),
        cwd=str(env.ws),
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=960,
        check=False,
    )
    assert proc1.returncode == 0, proc1.stderr or proc1.stdout
    assert_no_leaks(proc1.stdout, proc1.stderr)
    assert (out_dir / "graph_a.yaml").is_file()

    prompt2 = (
        f"Work only inside {env.ws} (do NOT inspect repo tests or write debug scripts importing opendv internals). "
        "Read .agents/skills/data-vault-2-modeling/SKILL.md, .agents/skills/opendv-modeling/SKILL.md, and `out/graph_a.yaml`. "
        f"Using ONLY `{opendv_cmd} ...` (do NOT create .opendv/): "
        "1) Run `model spec --part schema --out out/model_spec.json`, then run ONE short python snippet printing "
        "`data['examples']`, `data['constraints']`, the required/key fields of `DraftVaultIR` from `out/model_spec.json`, "
        "and all table/column/PK summaries from `out/profile_bundle.json`, "
        "2) Write valid `out/draft_ir.json` (with composite Hub business keys for `store_sales` and `inventory`, "
        "Links to `store`/`item`/`warehouse`, Satellites, 100% `column_triage`, and bind each Link source table "
        "referencing `hub_store`/`hub_item`/`hub_warehouse` with matching BK/BKCC) and `out/verify_req.json` (`{\"policy\": \"fast\"}`), "
        "3) Run `model verify --input out/verify_req.json --draft-ir out/draft_ir.json --profile out/profile_bundle.json --out out/verify_result.json` "
        "and apply any `remediation_hints` until `status == 'CERTIFIED_FAST'`."
    )
    proc2 = subprocess.run(
        external_mode1_argv(binary, str(env.ws), prompt2),
        cwd=str(env.ws),
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=960,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr or proc2.stdout
    assert_no_leaks(proc2.stdout, proc2.stderr)
    assert not (env.ws / ".opendv").exists(), "Mode-1 must leave zero .opendv/ bytes"

    verify_path = out_dir / "verify_result.json"
    assert verify_path.is_file(), f"Missing {verify_path}"
    ver_payload = json.loads(verify_path.read_text(encoding="utf-8"))
    ver_data = ver_payload.get("data", ver_payload)
    assert ver_data["status"] == "CERTIFIED_FAST", ver_data

    certified_ir = CertifiedVaultIR.model_validate(ver_data["certified_ir"])
    assert any(
        "store_sales" in h.hub_name.lower()
        or any("ss_ticket_number" in bk.col_name for bk in h.business_keys)
        for h in certified_ir.hubs
    )
    assert any(
        "inventory" in h.hub_name.lower() or len({bk.col_name for bk in h.business_keys}) >= 3
        for h in certified_ir.hubs
    )
    src_id = certified_ir.bronze_tables[0].source_id if certified_ir.bronze_tables else "src_00"
    mig = materialize_duckdb_local(
        certified_ir,
        tmp_path / "duckdb_step7",
        attachments=[SourceAttachment(source_id=src_id, kind="duckdb", path=slice_db)],
    )
    assert mig.verified is True and mig.rows_loaded >= 1
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


# ---------------------------------------------------------------------------
# L-J5: AdventureWorks 71-Table Sharding & Checkpoint Resume (Slow)
# ---------------------------------------------------------------------------


@pytest.mark.live_provider
@pytest.mark.live_e2e
@pytest.mark.slow
@pytest.mark.asyncio
async def test_live_e2e_j5_adventureworks_71_sharding_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-J5 (@slow): 71-table AdventureWorks sharded bootstrap, HTTP 50/500 guard, UNCERTIFIED_DRAFT resume, MAS CDK."""
    await require_verified_provider()
    harness = live_provider()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", CANARY_TOKEN)

    d5 = ensure_cached_dataset("D5_adventureworks_chinook")
    d5_ws = env.ws / "d5"
    d5_ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d5["adventureworks_sqlite"], d5_ws / "adventureworks_71.sqlite")
    shutil.copy2(d5["adventureworks_sidecar"], d5_ws / "adventureworks_sidecar.csv")
    shutil.copy2(d5["chinook_sqlite"], d5_ws / "chinook.sqlite")

    svc = env.make_service()
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                timeout_seconds=1200,
                max_turns=40,
                max_tokens=1_500_000,
                model_overrides=pinned_models(harness),
            )
        )
        pid = "lj5-aw-71"
        svc.init_project(
            ProjectInitReq(project_id=pid, domain_mode="arbitrary", domain_namespace="aw_erp")
        )
        aw_sidecar_meta = profile_source_with_metadata(
            "aw",
            "sqlite",
            str(d5_ws / "adventureworks_71.sqlite"),
            sidecar_paths=[str(d5_ws / "adventureworks_sidecar.csv")],
        )
        assert aw_sidecar_meta.sidecar_report is not None
        assert aw_sidecar_meta.sidecar_report.matched_columns >= 70
        svc.attach_source(
            pid,
            SourceAttachReq(
                kind="sqlite",
                uri_or_filename="d5/adventureworks_71.sqlite",
                sidecar_paths=["d5/adventureworks_sidecar.csv"],
            ),
        )
        svc.attach_source(
            pid,
            SourceAttachReq(kind="sqlite", uri_or_filename="d5/chinook.sqlite"),
        )

        profs = profile_from_state(svc, pid)
        aw_prof = next(p for p in profs if len(p.tables) == 71)
        aw_id_to_name = {t.table_id: t.table_name for t in aw_prof.tables}
        assert any(
            o.edge_kind == "self_table_hierarchy"
            and aw_id_to_name.get(o.left_table_id) == "Production_BillOfMaterials"
            for o in aw_prof.pk_containment_overlaps
        )
        assert any(
            aw_id_to_name.get(o.left_table_id) == "Sales_SalesOrderHeader"
            and o.left_col == "SalesPersonID"
            for o in aw_prof.pk_containment_overlaps
        )

        full_req = source_profiles_to_grounding_request(
            [aw_prof], max_tables=1000, max_columns=20000
        )
        assert len(full_req.tables) == 71
        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
                r_http = await client.post(
                    "/api/v1/ontology/ground",
                    json={"request": full_req.model_dump(mode="json")},
                )
                assert r_http.status_code in {400, 422}

        aw_harness = resolve_harness(svc.get_settings(), svc.secret_store)
        aw_packets = build_bootstrap_packets(aw_prof.tables)
        with pytest.raises(OpenDVError) as ckpt_exc:
            await bootstrap_glossary_phase_a(
                svc.project_service,
                pid,
                harness=aw_harness,
                packets=aw_packets,
                table_profiles=aw_prof.tables,
                source_profiles=[aw_prof],
                budget=HarnessBudget(max_turns=1, max_tokens=150_000, timeout_seconds=600),
            )
        assert ckpt_exc.value.error_code == ErrorCode.UNCERTIFIED_DRAFT
        ckpt_draft = get_staged_glossary_draft(svc.project_service, pid)
        assert ckpt_draft is not None and len(ckpt_draft.completed_cluster_shards) >= 1

        run4 = await svc.start_ontology_construction(
            pid, OntologyConstructReq(discovery_mode="incremental_new")
        )
        assert run4.status == "HOLD_CHECKPOINTED"
        d_draft = get_staged_glossary_draft(svc.project_service, pid)
        assert d_draft is not None
        svc.approve_glossary(
            pid, GlossaryApproveReq(expected_draft_sha256=d_draft.draft_sha256, approved_by="uat5")
        )
        await svc.resume_glossary_approved_run(pid, run4.run_id)
        await resolve_svc_ontology_holds(svc, pid, run4.run_id)
        assert_no_leaks(event_logs_text(svc, pid, run4.run_id))

        rcpts = grounding_receipts_for_run(svc, pid, run4.run_id)
        assert len(rcpts) >= 1
        assert all(r["provenance"] == "server_verified" for r in rcpts)
        assert all(r["knowledge_source_kind"] == "pinned_glossary" for r in rcpts)

        ont_json, _ = svc.export_ontology(pid, fmt="json", include_staged=True)
        existing_ont = GraphAOntology.model_validate_json(ont_json)
        assert len(existing_ont.concepts) >= 1
        staged_ops_u5, _ = collect_staged_commit_ops(svc, pid)
        has_sales_detail_mas = any(
            op.op_type in {"AddConcept", "SetConceptGovernanceTags"}
            and any("SalesOrderDetail" in m for m in op.governance_constraints.get("mas_cdks", []))
            for op in staged_ops_u5
        ) or any(
            "SalesOrderDetail" in m
            for c in existing_ont.concepts
            for m in c.governance_constraints.get("mas_cdks", [])
        )
        assert has_sales_detail_mas, (
            f"Missing SalesOrderDetail MAS CDK; concepts={len(existing_ont.concepts)}"
        )
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes

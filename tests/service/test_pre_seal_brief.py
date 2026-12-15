"""Phase 2C tests for Pre-Seal Executive Brief, LRU cache, PII ordering, and Horizon ratification."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import (
    AntiPatternJustification,
    HorizonCriticVerdict,
    IRProverReport,
    PromotedConstraintFinding,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import RevisionMetadata, TrustedWorkspaceSpec, compute_workspace_agents_sha256
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    WaveMutation,
)
from opendv.models.scoring import PreSealBriefReq
from opendv.models.sources import SourceProfile
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import HorizonActionReq, WaiverSubmitReq
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.service.workflows._vault_revisions import (
    load_cegar_result,
    save_cegar_result,
    save_horizon_assumption_revision,
)
from opendv.modeling import DVModelingResult
from opendv.verifier import VerifierReport
from tests.helpers import DeterministicMockHarness, MockTurnScript
from tests.storage.test_sample_proof_prover import _ir_and_profiles


def _seed_brief_project(
    tmp_path: Path,
    *,
    harness: DeterministicMockHarness | None = None,
    project_id: str = "proj-brief",
) -> tuple[OpenDVService, str, str, str]:
    ws = tmp_path / f"ws_{project_id}"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "orders.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE orders (order_id TEXT PRIMARY KEY, amount INTEGER)")
    conn.execute("INSERT INTO orders VALUES ('O-1', 100)")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "state", harness=harness)
    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="orders_ns"))
    attached = svc.attach_source(
        project_id, req=SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file))
    )
    sid = attached.source_id
    tid = svc.list_tables_index(project_id)[0].table_id
    ir, _ = _ir_and_profiles(source_id=sid, table_id=tid)
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="orders_ns",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:orders:Order",
                concept_name="Order",
                description="Commercial order record with [REDACTED_EMAIL] cleaned.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(source_id=sid, table_id=tid, col_name="order_id")
                ],
            )
        ],
    )
    ir_payload = ir.model_dump(mode="json")
    ont_payload = ont.model_dump(mode="json")
    view = svc.project_service.get_project_view(project_id)
    wid = view.open_wave_id or "wave-001"
    meta = RevisionMetadata(actor="human", reason="seed brief test")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=meta,
                ),
            ],
            project_updates=ProjectHeadUpdate(
                active_ontology_rev_id="ont-1",
                active_vault_ir_rev_id="ir-1",
            ),
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid,
                    active_vault_ir_rev_id="ir-1",
                    certification_status="CERTIFIED",
                )
            ],
        )
    )
    return svc, wid, sid, tid


def _default_brief_payload() -> dict[str, Any]:
    return {
        "executive_summary": "Vault health is strong across all pillars.",
        "top_risks_explained": ["Hub key tier should remain global."],
        "tradeoff_notes": ["No active waivers applied."],
        "recommended_actions": ["Run sample-proof before sealing."],
    }


def test_pre_seal_brief_cache_invalidation_prompt_isolation_and_lru(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify hit/miss, waiver/V6/V8 key invalidation, prompt isolation, and 32-row LRU eviction."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))

    harness = DeterministicMockHarness(
        scripts_by_agent={"dv-preseal-brief": [MockTurnScript(structured_output=_default_brief_payload())]}
    )
    svc, wid, sid, tid = _seed_brief_project(tmp_path, harness=harness)
    try:
        # 1. Miss then hit, and zero full-IR / 7-tuple leakage in prompt
        r1 = asyncio.run(svc.generate_pre_seal_brief("proj-brief"))
        assert r1.cache_status == "miss"
        assert r1.project_id == "proj-brief"
        assert r1.wave_id == wid
        assert harness.calls == 1

        prompt_json = json.loads(harness.requests[0].prompt)
        assert set(prompt_json.keys()) == {
            "score_report",
            "top_risks",
            "v8_horizon_summary",
            "concept_descriptions",
        }
        assert "hubs" not in prompt_json
        assert "satellites" not in prompt_json
        assert "graph_b_columns_7tuple" not in prompt_json
        assert "[REDACTED_EMAIL]" not in harness.requests[0].prompt

        r2 = asyncio.run(svc.generate_pre_seal_brief("proj-brief"))
        assert r2.cache_status == "hit"
        assert r2.cache_key == r1.cache_key
        assert harness.calls == 1

        # force_refresh=True bypasses hit read and refreshes row
        r_refresh = asyncio.run(
            svc.generate_pre_seal_brief("proj-brief", PreSealBriefReq(force_refresh=True))
        )
        assert r_refresh.cache_status == "miss"
        assert r_refresh.cache_key == r1.cache_key
        assert harness.calls == 2

        # 2. Waiver change transitively updates score/constraints -> new cache key
        svc.submit_vault_waiver(
            "proj-brief",
            WaiverSubmitReq(
                waiver_id="WAIV-001",
                rule_id="DV-AP-001",
                entity_name="sat_customer_pii",
                rationale="Approved intentional layout for Wave 1 governance review.",
            ),
        )
        r_waived = asyncio.run(svc.generate_pre_seal_brief("proj-brief"))
        assert r_waived.cache_status == "miss"
        assert r_waived.cache_key != r1.cache_key

        # 3. V6 prover receipt change -> new cache key
        ir = svc.get_vault_ir("proj-brief")
        ir_sha = sha256_jcs(ir.model_dump(mode="json"))
        v6_rep = VerifierReport(
            passed=True,
            prover_report=IRProverReport(
                dyn_results={"DV-01": True},
                ast_violations=[],
                empirical_smells=[],
                counterexamples=[],
            ),
            v1_v6_fail_count=0,
            v6b_fail_count=0,
            deterministic_energy=0,
            energy_e=0,
        )
        svc.runtime_store.upsert_verify_receipt(
            "proj-brief",
            wave_id=wid,
            ir_sha256=ir_sha,
            report_json=v6_rep.model_dump_json(),
        )
        r_v6 = asyncio.run(svc.generate_pre_seal_brief("proj-brief"))
        assert r_v6.cache_status == "miss"
        assert r_v6.cache_key not in (r1.cache_key, r_waived.cache_key)

        # 4. V8 verdict change -> new cache key
        record_run_state(
            svc.runtime_store,
            "proj-brief",
            RunStateResp(
                run_id="run-v8-1",
                project_id="proj-brief",
                step="step6",
                status="COMPLETED",
                policy="balanced",
                phase="wave_certified",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=100,
                last_seq=1,
            ),
        )
        save_cegar_result(
            svc.runtime_store,
            "proj-brief",
            "run-v8-1",
            DVModelingResult(
                run_id="run-v8-1",
                status="CERTIFIED",
                next_action="READY_FOR_DOWNSTREAM",
                wave_number=1,
                policy="balanced",
                attempts_used=1,
                certified_ir=ir,
                v8_verdict=HorizonCriticVerdict(
                    score=88,
                    classification="REASONABLY_STABLE",
                    evaluated_ir_sha256=ir_sha,
                ),
            ),
        )
        r_v8 = asyncio.run(svc.generate_pre_seal_brief("proj-brief"))
        assert r_v8.cache_status == "miss"
        assert r_v8.cache_key not in (r1.cache_key, r_waived.cache_key, r_v6.cache_key)

        # 5. 32-row LRU eviction in runtime.sqlite
        for idx in range(35):
            svc.runtime_store.upsert_pre_seal_brief(
                "proj-brief",
                cache_key=f"k-{idx:03d}",
                wave_id=wid,
                vault_ir_sha256=ir_sha,
                payload_json=r_v8.model_dump_json(),
                max_entries_per_project=32,
            )
        with sqlite3.connect(svc.runtime_store.db_path) as conn:
            rows = conn.execute(
                "SELECT cache_key FROM pre_seal_brief_cache WHERE project_id = ?",
                ("proj-brief",),
            ).fetchall()
        kept_keys = {row[0] for row in rows}
        assert len(kept_keys) == 32
        assert "k-034" in kept_keys
        assert "k-000" not in kept_keys
    finally:
        svc.close()


def test_pre_seal_brief_pii_ordering_outbound_block_and_concurrency_semaphore(
    tmp_path: Path,
) -> None:
    """Verify outbound PII/placeholder block, LLM output validation BEFORE M-MAD, and Semaphore(2)."""
    # 1. LLM output mentioning Claude/Gemini passes validation and anonymizes to [REDACTED_MODEL]
    h_mmad = DeterministicMockHarness(
        scripts_by_agent={
            "dv-preseal-brief": [
                MockTurnScript(
                    structured_output={
                        "executive_summary": "Claude and Gemini reviewed the Vault quality.",
                        "top_risks_explained": ["Antigravity highlighted Hub key tier."],
                        "tradeoff_notes": [],
                        "recommended_actions": [],
                    }
                )
            ]
        }
    )
    svc_mmad, _, _, _ = _seed_brief_project(tmp_path, harness=h_mmad, project_id="proj-mmad")
    try:
        res = asyncio.run(svc_mmad.generate_pre_seal_brief("proj-mmad"))
        assert "[REDACTED_MODEL]" in res.executive_summary
        assert "Claude" not in res.executive_summary
        assert "Gemini" not in res.executive_summary
        assert "[REDACTED_MODEL]" in res.top_risks_explained[0]
    finally:
        svc_mmad.close()

    # 2. LLM output containing <MASKED_PII> fails BEFORE M-MAD with REDACTED_PLACEHOLDER_LEAK
    h_leak = DeterministicMockHarness(
        scripts_by_agent={
            "dv-preseal-brief": [
                MockTurnScript(
                    structured_output={
                        "executive_summary": "Leaked <MASKED_PII> placeholder in output.",
                        "top_risks_explained": [],
                        "tradeoff_notes": [],
                        "recommended_actions": [],
                    }
                )
            ]
        }
    )
    svc_leak, _, _, _ = _seed_brief_project(tmp_path, harness=h_leak, project_id="proj-leak")
    try:
        with pytest.raises(OpenDVError) as exc_leak:
            asyncio.run(svc_leak.generate_pre_seal_brief("proj-leak"))
        assert exc_leak.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK
    finally:
        svc_leak.close()

    # 3. LLM output containing raw PII fails with UNREDACTED_SCAN_BLOCKED
    h_pii_out = DeterministicMockHarness(
        scripts_by_agent={
            "dv-preseal-brief": [
                MockTurnScript(
                    structured_output={
                        "executive_summary": "Contact steward alice@example.com immediately.",
                        "top_risks_explained": [],
                        "tradeoff_notes": [],
                        "recommended_actions": [],
                    }
                )
            ]
        }
    )
    svc_pii_out, _, _, _ = _seed_brief_project(tmp_path, harness=h_pii_out, project_id="proj-piiout")
    try:
        with pytest.raises(OpenDVError) as exc_pii_out:
            asyncio.run(svc_pii_out.generate_pre_seal_brief("proj-piiout"))
        assert exc_pii_out.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED
    finally:
        svc_pii_out.close()

    # 4. Outbound prompt containing raw PII/placeholder fails BEFORE harness dispatch
    h_outbound = DeterministicMockHarness(
        scripts_by_agent={"dv-preseal-brief": [MockTurnScript(structured_output=_default_brief_payload())]}
    )
    svc_out, wid, _, _ = _seed_brief_project(tmp_path, harness=h_outbound, project_id="proj-outpii")
    try:
        ir = svc_out.get_vault_ir("proj-outpii")
        ir_sha = sha256_jcs(ir.model_dump(mode="json"))
        record_run_state(
            svc_out.runtime_store,
            "proj-outpii",
            RunStateResp(
                run_id="run-out-pii",
                project_id="proj-outpii",
                step="step6",
                status="COMPLETED",
                policy="balanced",
                phase="wave_certified",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=10,
                last_seq=1,
            ),
        )
        save_cegar_result(
            svc_out.runtime_store,
            "proj-outpii",
            "run-out-pii",
            DVModelingResult(
                run_id="run-out-1",
                status="CERTIFIED",
                next_action="READY_FOR_DOWNSTREAM",
                wave_number=1,
                policy="balanced",
                attempts_used=1,
                certified_ir=ir,
                v8_verdict=HorizonCriticVerdict(
                    score=75,
                    classification="HUMAN_REVIEW_REQUIRED",
                    evaluated_ir_sha256=ir_sha,
                    promoted_constraints=[
                        PromotedConstraintFinding(
                            finding_id="p-1",
                            brk_code="BRK-01",
                            anchor_kind="ontology_concept",
                            concept_uri="urn:orders:Order",
                            title="Email leak alice@example.com in outbound summary",
                            rationale="Contains raw email",
                            severity="HIGH",
                            blast_radius="IRREVERSIBLE_REKEY",
                            entity_name="hub_customer",
                        )
                    ],
                ),
            ),
        )
        with pytest.raises(OpenDVError) as exc_out:
            asyncio.run(svc_out.generate_pre_seal_brief("proj-outpii"))
        assert exc_out.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED
        assert h_outbound.calls == 0
    finally:
        svc_out.close()

    # 5. Per-event-loop asyncio.Semaphore(2) limits concurrent brief dispatches
    inflight = 0
    max_inflight = 0

    async def _track_concurrency(_req: Any) -> None:
        nonlocal inflight, max_inflight
        inflight += 1
        max_inflight = max(max_inflight, inflight)
        await asyncio.sleep(0.05)
        inflight -= 1

    h_sem = DeterministicMockHarness(
        selector=lambda _r: MockTurnScript(structured_output=_default_brief_payload()),
        on_turn=_track_concurrency,
    )
    svc_sem, _, _, _ = _seed_brief_project(tmp_path, harness=h_sem, project_id="proj-sem")
    try:
        async def _burst() -> None:
            await asyncio.gather(
                *(
                    svc_sem.generate_pre_seal_brief(
                        "proj-sem", PreSealBriefReq(force_refresh=True)
                    )
                    for _ in range(4)
                )
            )

        asyncio.run(_burst())
        assert h_sem.calls == 4
        assert max_inflight == 2
    finally:
        svc_sem.close()


def test_pre_seal_brief_async_post_delete_prevents_orphan_row_resurrection(
    tmp_path: Path,
) -> None:
    """Concurrent delete_project() during await harness.run_turn() must prevent cache write."""
    deleted_during_turn = False
    should_delete = False

    def _delete_mid_turn(_req: Any) -> None:
        nonlocal deleted_during_turn
        if should_delete:
            svc.delete_project("proj-del")
            deleted_during_turn = True

    harness = DeterministicMockHarness(
        selector=lambda _r: MockTurnScript(structured_output=_default_brief_payload()),
        on_turn=_delete_mid_turn,
    )
    svc, _, _, _ = _seed_brief_project(tmp_path, harness=harness, project_id="proj-del")
    try:
        # Warm cache first so pre_seal_brief_cache table exists and holds 1 row
        r_warm = asyncio.run(svc.generate_pre_seal_brief("proj-del"))
        assert r_warm.cache_status == "miss"
        should_delete = True
        with pytest.raises(OpenDVError) as exc_del:
            asyncio.run(
                svc.generate_pre_seal_brief("proj-del", PreSealBriefReq(force_refresh=True))
            )
        assert exc_del.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
        assert deleted_during_turn is True
        with sqlite3.connect(svc.runtime_store.db_path) as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM pre_seal_brief_cache WHERE project_id = ?",
                ("proj-del",),
            ).fetchone()[0]
        assert cnt == 0
    finally:
        svc.close()


def test_pre_seal_brief_stateless_trust_and_unconfigured_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify stateless builtin pack trust, workspace override verification, and 422 unconfigured."""
    state_root = tmp_path / "stateless_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.setenv("PATH", "")
    for env_key in (
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENDV_CLAUDE_BIN",
        "OPENDV_AGY_BIN",
        "CLAUDE_CODE_USE_BEDROCK",
    ):
        monkeypatch.delenv(env_key, raising=False)

    ir, _ = _ir_and_profiles(source_id="s1", table_id="s1:customers")
    ir_path = tmp_path / "ir.json"
    ir_path.write_text(ir.model_dump_json(), encoding="utf-8")

    # 1. Fail closed when no harness/driver is configured (managed & stateless)
    from opendv.service.vault_analysis_svc import VaultAnalysisService

    with pytest.raises(OpenDVError) as exc_unconf:
        asyncio.run(
            VaultAnalysisService().generate_pre_seal_brief_stateless(
                ir_path, state_dir=state_root
            )
        )
    assert exc_unconf.value.error_code in (
        ErrorCode.AGENT_NOT_CONFIGURED,
        ErrorCode.DRIVER_MISSING,
    )

    # 2. Stateless with injected harness uses builtin pack & cache_status="bypass" (zero .opendv)
    h = DeterministicMockHarness(
        selector=lambda _r: MockTurnScript(structured_output=_default_brief_payload())
    )
    res_builtin = asyncio.run(
        VaultAnalysisService().generate_pre_seal_brief_stateless(
            ir_path,
            state_dir=state_root,
            injected_harness=h,
        )
    )
    assert res_builtin.cache_status == "bypass"
    assert res_builtin.project_id is None
    assert not (tmp_path / ".opendv").exists()

    # 3. Untrusted workspace override fails closed; trusted workspace override succeeds
    ws_override = tmp_path / "ws_ovr"
    pack_dir = ws_override / ".opendv" / "agents" / "dv-preseal-brief"
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "SKILL.md").write_text(
        "---\n"
        "agent_id: dv-preseal-brief\n"
        "name: Custom Brief\n"
        "role: Custom Brief Role\n"
        "stage: step6\n"
        "model_tier: STANDARD_WORKER\n"
        "allowed_tools: []\n"
        "---\n\nCustom override instructions.\n",
        encoding="utf-8",
    )
    with pytest.raises(OpenDVError) as exc_untrusted:
        asyncio.run(
            VaultAnalysisService().generate_pre_seal_brief_stateless(
                ir_path,
                workspace_root=ws_override,
                state_dir=state_root,
                injected_harness=h,
            )
        )
    assert exc_untrusted.value.error_code == ErrorCode.UNTRUSTED_WORKSPACE_OVERRIDE

    digest = compute_workspace_agents_sha256(ws_override)
    assert digest is not None
    from opendv.service.settings_store import SettingsStore

    st = SettingsStore(user_state_dir=state_root)
    cur = st.load_settings()
    st.save_settings(
        cur.model_copy(
            update={
                "trusted_workspaces": [
                    TrustedWorkspaceSpec(
                        workspace_root=str(ws_override.resolve()),
                        agent_pack_sha256=digest,
                        trusted_at="2026-12-15T00:00:00Z",
                    )
                ]
            }
        )
    )
    res_trusted = asyncio.run(
        VaultAnalysisService().generate_pre_seal_brief_stateless(
            ir_path,
            workspace_root=ws_override,
            state_dir=state_root,
            injected_harness=h,
        )
    )
    assert res_trusted.cache_status == "bypass"
    assert res_trusted.cache_key != res_builtin.cache_key
    assert "Custom override instructions." in h.requests[-1].system_instructions


def test_horizon_ratification_guards_entity_names_and_revision_writer(
    tmp_path: Path,
) -> None:
    """Verify POST /vault/horizon/ratify guards (400/409/201) and save_horizon_assumption_revision."""
    svc, wid, _, _ = _seed_brief_project(tmp_path, project_id="proj-ratify")
    app = create_app(svc)
    client = TestClient(app)
    try:
        # 1. save_horizon_assumption_revision rejects blank brk_code and persists entity_names + brk_code
        with pytest.raises(OpenDVError) as exc_blank:
            save_horizon_assumption_revision(
                svc.project_service,
                "proj-ratify",
                HorizonActionReq(action="accept", brk_code="  "),
            )
        assert exc_blank.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        direct = save_horizon_assumption_revision(
            svc.project_service,
            "proj-ratify",
            HorizonActionReq(action="accept", notes="Direct persist"),
            brk_code="BRK-05",
            entity_names=["hub_customer", "hub_customer", "sat_customer_pii"],
        )
        assert direct.brk_code == "BRK-05"
        assert direct.entity_names == ["hub_customer", "sat_customer_pii"]

        # 2. POST /vault/horizon/ratify rejects missing/blank brk_code & action != accept (400)
        for bad_body in (
            {"action": "accept"},
            {"action": "accept", "brk_code": "   "},
            {"action": "steer", "brk_code": "BRK-01"},
        ):
            r_bad = client.post("/api/v1/projects/proj-ratify/vault/horizon/ratify", json=bad_body)
            assert r_bad.status_code == 400
            assert r_bad.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

        # 3. 409 PROJECT_JOB_ACTIVE when an active lease exists
        svc.runtime_store.claim_lease(
            "proj-ratify",
            lease_key="active_job_lease:proj-ratify",
            lease_kind="active_job_lease",
            target_id=None,
            holder_run_id="run-active-1",
            holder_pid=os.getpid(),
            process_start_ts=1,
            host_id="remote-worker",
            ttl_seconds=120,
            step="step6",
        )
        r_active = client.post(
            "/api/v1/projects/proj-ratify/vault/horizon/ratify",
            json={"action": "accept", "brk_code": "BRK-01", "entity_names": ["hub_customer"]},
        )
        assert r_active.status_code == 409
        assert r_active.json()["error_code"] == "PROJECT_JOB_ACTIVE"
        svc.runtime_store.release_lease(
            "proj-ratify",
            lease_key="active_job_lease:proj-ratify",
            holder_run_id="run-active-1",
        )

        # 4. 201 Created persists entity_names & real brk_code
        r_ok = client.post(
            "/api/v1/projects/proj-ratify/vault/horizon/ratify",
            json={
                "action": "accept",
                "brk_code": "BRK-03",
                "entity_names": ["hub_customer"],
                "notes": "Ratified entity trade-off",
            },
        )
        assert r_ok.status_code == 201
        body = r_ok.json()
        assert body["brk_code"] == "BRK-03"
        assert body["entity_names"] == ["hub_customer"]

        # 5. 409 WAVE_SEALED when wave is sealed
        v_seal = svc.project_service.get_project_view("proj-ratify")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-ratify",
                required_lease_epoch=v_seal.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id=wid,
                        status="SEALED",
                        sealed_at="2026-12-15T00:00:00+00:00",
                    )
                ],
            )
        )
        r_sealed = client.post(
            "/api/v1/projects/proj-ratify/vault/horizon/ratify",
            json={
                "action": "accept",
                "wave_id": wid,
                "brk_code": "BRK-01",
                "entity_names": ["hub_customer"],
            },
        )
        assert r_sealed.status_code == 409
        assert r_sealed.json()["error_code"] == "WAVE_SEALED"
    finally:
        svc.close()

"""Phase 2 & 3 Stage 3 service, runtime SQLite v3, progress telemetry, and preview tests."""

from __future__ import annotations

import ast
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Literal

import pytest

from opendv.agents._pii_redact import redact_telemetry_text
from opendv.modeling import DVModelingResult
from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.modeling._modeling_progress import (
    _MAX_PROGRESS_FRAMES,
    _MAX_PROGRESS_PAYLOAD_BYTES,
    emit_modeling_progress,
)
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import ClarificationQuestion, VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ModelingProgressPayload
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionPatchReq,
    ProjectModelingDecision,
)
from opendv.models.modeling_preferences import NextActionEnum
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    WaveMutation,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import (
    DraftPreviewRecord,
    HorizonCriticVerdict,
    VaultPreviewLineage,
    WaiverSubmitReq,
)
from opendv.project.stores._sqlite_ddl import RUNTIME_USER_VERSION
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.app_service import OpenDVService
from opendv.service.bundles.exporter import export_project_bundle
from opendv.service.bundles.importer import import_project_bundle
from opendv.service.guided_translator import GuidedUxTranslator, contains_forbidden_jargon
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii
from opendv.service.workflows._run_adapters import ServiceRunEventSink
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.service.workflows._vault_decisions import (
    create_modeling_decision,
    list_modeling_decisions,
    load_effective_active_decisions,
    patch_modeling_decision,
)
from opendv.service.workflows._vault_provenance import compute_wave_input_provenance
from opendv.service.workflows._vault_revisions import persist_cegar_result, save_cegar_result
from opendv.service.workflows._vault_views import build_vault_guided_view, build_vault_run_preview
from opendv.service.workflows._visibility_lineage import project_lineage_from_ir_dict
from opendv.verifier.ports import VerifierReport
from tests.helpers.archive_builder import ArchiveFixtureBuilder
from tests.storage.test_sample_proof_prover import _ir_and_profiles


def _seed_v2_runtime_db(db_path: Path) -> None:
    """Create a legacy v2 runtime.sqlite (6 tables, user_version=2, no run_draft_previews)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    for stmt in (
        "CREATE TABLE leases (lease_key TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
        "lease_kind TEXT NOT NULL, target_id TEXT, holder_run_id TEXT NOT NULL, "
        "holder_pid INTEGER NOT NULL, process_start_ts INTEGER NOT NULL, host_id TEXT NOT NULL, "
        "lease_epoch INTEGER NOT NULL DEFAULT 0, harness_provider TEXT, step TEXT, "
        "heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL)",
        "CREATE TABLE control_signals (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
        "project_id TEXT NOT NULL, run_id TEXT NOT NULL, signal_id TEXT NOT NULL UNIQUE, "
        "payload_json TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE run_events (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
        "seq INTEGER NOT NULL, ts TEXT NOT NULL, event_type TEXT NOT NULL, step TEXT NOT NULL, "
        "payload_json TEXT NOT NULL, PRIMARY KEY (project_id, run_id, seq))",
        "CREATE TABLE run_state_records (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
        "record_kind TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 0, attempt_id TEXT, "
        "payload_json TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (project_id, run_id, record_kind, seq))",
        "CREATE TABLE sample_proof_cache (project_id TEXT NOT NULL, cache_key TEXT NOT NULL, "
        "wave_id TEXT NOT NULL, vault_ir_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, PRIMARY KEY (project_id, cache_key))",
        "CREATE TABLE wave_verify_receipts (project_id TEXT NOT NULL, wave_id TEXT NOT NULL, "
        "ir_sha256 TEXT NOT NULL, report_json TEXT NOT NULL, verified_at TEXT NOT NULL, "
        "PRIMARY KEY (project_id, wave_id, ir_sha256))",
    ):
        conn.execute(stmt)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()


def _init_vault_project(tmp_path: Path, project_id: str = "proj-s3-svc") -> tuple[OpenDVService, str, str]:
    ws = tmp_path / f"ws_{project_id}"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "sample.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE customers (cust_id TEXT PRIMARY KEY, email TEXT, tier_code TEXT)")
    conn.execute("INSERT INTO customers VALUES ('C-1', 'c1@example.com', 'GOLD')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / f"state_{project_id}")
    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="opendv_test"))
    attached = svc.attach_source(project_id, req=SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file)))
    tid = svc.list_tables_index(project_id)[0].table_id
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="opendv_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:Customer",
                concept_name="Customer",
                description="Customer entity",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[ConceptTableBinding(source_id=attached.source_id, table_id=tid, col_name="cust_id")],
            )
        ],
    )
    ont_payload = ont.model_dump(mode="json")
    view = svc.project_service.get_project_view(project_id)
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-rev-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=RevisionMetadata(actor="human", reason="s3 test seed"),
                )
            ],
            project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-rev-1"),
        )
    )
    return svc, attached.source_id, tid


def _run_state(
    run_id: str,
    project_id: str,
    *,
    step: Literal["step4", "step6"] = "step6",
    status: Literal["RUNNING", "COMPLETED"] = "RUNNING",
    phase: str = "synthesis",
    attempt: int = 1,
    turns: int = 1,
    tokens: int = 50,
) -> RunStateResp:
    return RunStateResp(
        run_id=run_id,
        project_id=project_id,
        step=step,
        status=status,
        policy="balanced",
        phase=phase,
        attempt=attempt,
        budget_turns_used=turns,
        budget_tokens_used=tokens,
    )


def _dv_result(
    run_id: str,
    *,
    status: Literal["CERTIFIED", "UNCERTIFIED_DRAFT"] = "CERTIFIED",
    next_action: NextActionEnum = "READY_FOR_DOWNSTREAM",
    wave_number: int = 1,
    certified_ir: Any = None,
    verifier_report: VerifierReport | None = None,
    advisories: list[ClarificationQuestion] | None = None,
    v8_verdict: HorizonCriticVerdict | None = None,
) -> DVModelingResult:
    return DVModelingResult(
        run_id=run_id,
        status=status,
        next_action=next_action,
        policy="balanced",
        wave_number=wave_number,
        attempts_used=1,
        certified_ir=certified_ir,
        verifier_report=verifier_report,
        advisories=advisories or [],
        v8_verdict=v8_verdict,
    )


def test_p2_runtime_sqlite_v2_to_v3_migration_upsert_and_purge(tmp_path: Path) -> None:
    """Verify fresh v6 creation, ?mode=ro safety on v2, v2->v6 upgrade, O(1) upsert, and purge."""
    fresh_store = SqliteRuntimeStore(tmp_path / "fresh_home")
    assert fresh_store.get_draft_preview("proj-fresh", "run-1") is None
    fresh_store.upsert_draft_preview("proj-fresh", "run-1", '{"run_id":"run-1","attempt":1}', updated_at="2026-01-01T00:00:00Z")
    with sqlite3.connect(fresh_store.db_path) as conn_fresh:
        assert int(conn_fresh.execute("PRAGMA user_version").fetchone()[0]) == RUNTIME_USER_VERSION == 6
        assert conn_fresh.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='run_draft_previews'").fetchone() is not None

    v2_store = SqliteRuntimeStore(tmp_path / "v2_home")
    _seed_v2_runtime_db(v2_store.db_path)
    assert v2_store.get_draft_preview("proj-a", "run-1") is None
    with sqlite3.connect(v2_store.db_path) as conn_ro:
        assert int(conn_ro.execute("PRAGMA user_version").fetchone()[0]) == 2
        assert conn_ro.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_draft_previews'").fetchone() is None

    v2_store.upsert_draft_preview("proj-a", "run-1", '{"run_id":"run-1","attempt":1}', updated_at="2026-01-01T00:01:00Z")
    v2_store.upsert_draft_preview("proj-a", "run-1", '{"run_id":"run-1","attempt":2}', updated_at="2026-01-01T00:02:00Z")
    v2_store.upsert_draft_preview("proj-b", "run-1", '{"run_id":"run-1","attempt":1}', updated_at="2026-01-01T00:03:00Z")
    assert v2_store.get_draft_preview("proj-a", "run-1") == '{"run_id":"run-1","attempt":2}'
    assert v2_store.get_draft_preview("proj-b", "run-1") == '{"run_id":"run-1","attempt":1}'

    with sqlite3.connect(v2_store.db_path) as conn_v3:
        assert int(conn_v3.execute("PRAGMA user_version").fetchone()[0]) == RUNTIME_USER_VERSION == 6
        assert int(conn_v3.execute("SELECT COUNT(*) FROM run_draft_previews WHERE project_id = ? AND run_id = ?", ("proj-a", "run-1")).fetchone()[0]) == 1

    v2_store.purge_project_runtime_state("proj-a")
    assert v2_store.get_draft_preview("proj-a", "run-1") is None
    assert v2_store.get_draft_preview("proj-b", "run-1") == '{"run_id":"run-1","attempt":1}'


def test_p2_modeling_progress_payload_bounds_redaction_and_import_safety(tmp_path: Path) -> None:
    """Verify Layer-3 import safety, shard coalescing + uncapped milestone emission, <=8192B truncation, omitted status, and PII scrubbing."""
    mod_path = Path(__file__).resolve().parents[2] / "src" / "opendv" / "modeling" / "_modeling_progress.py"
    tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
    imported_opendv: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_opendv.update(a.name for a in node.names if a.name.startswith("opendv"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("opendv"):
            imported_opendv.add(node.module)
    assert imported_opendv and all(m.startswith("opendv.models.") for m in imported_opendv), imported_opendv
    assert "status" not in ModelingProgressPayload.model_fields

    store = SqliteRuntimeStore(tmp_path / "prog_home")
    pid = "proj-p2-prog"
    sink = ServiceRunEventSink(store, pid)
    seq_ref = [0]
    emitted = [
        emit_modeling_progress(
            sink, "run-p2-cap", phase="synthesis", stage_id="S6-02", attempt=1, max_attempts=3,
            item_kind="shard", item_label=f"Shard {idx}", completed=idx, total=260, seq_ref=seq_ref,
        )
        for idx in range(1, _MAX_PROGRESS_FRAMES + 6)
    ]
    # Coalescing reduces intermediate shard frames (1, 11, 21, ..., 251 -> 26 frames)
    assert emitted[0] is True and sum(emitted) < _MAX_PROGRESS_FRAMES
    # Milestone transitions emit uncapped even after >250 progress calls
    assert emit_modeling_progress(
        sink, "run-p2-cap", phase="gates", stage_id="S6-04", attempt=1, max_attempts=3,
        item_kind="gate", item_label="Gates complete", completed=1, total=1, seq_ref=seq_ref,
    ) is True
    cap_events = store.tail_run_events(pid, "run-p2-cap", since_seq=0).events
    assert len(cap_events) == sum(emitted) + 1 and all("status" not in ev.payload for ev in cap_events)

    assert emit_modeling_progress(
        sink, "run-p2-big", phase="gates", stage_id="S6-04", attempt=1, max_attempts=3,
        item_kind="gate", item_label="L" * 160, completed=1, total=1, stage="S" * 240,
        recent_items=[f"item_{i}_" + ("x" * 155) for i in range(50)], seq_ref=[0],
    )
    big_ev = store.tail_run_events(pid, "run-p2-big", since_seq=0).events[-1]
    assert len(json.dumps(big_ev.payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= _MAX_PROGRESS_PAYLOAD_BYTES
    assert "status" not in big_ev.payload and len(ModelingProgressPayload.model_validate(big_ev.payload).recent_items) < 50

    assert emit_modeling_progress(
        sink, "run-p2-pii", phase="v7_critic", stage_id="S6-04", attempt=1, max_attempts=3,
        item_kind="critic", item_label="Contact alice@example.com SSN 123-45-6789 <MASKED_PII>",
        completed=1, total=1, stage="Reviewing | name | ssn |\n| --- | --- |\n| Alice | 123-45-6789 | [REDACTED_EMAIL]",
        recent_items=["Owner bob@corp.test phone 555-123-4567", "| routing | ssn |\n| --- | --- |\n| 021000021 | 987-65-4321 |"],
        sanitize_text=lambda txt: redact_telemetry_text(scrub_jargon_and_pii(txt)), seq_ref=[0],
    )
    dumped = json.dumps(store.tail_run_events(pid, "run-p2-pii", since_seq=0).events[-1].payload)
    for forbidden in ("alice@example.com", "bob@corp.test", "123-45-6789", "987-65-4321", "555-123-4567", "021000021", "<MASKED_PII>", "[REDACTED_EMAIL]"):
        assert forbidden not in dumped


def test_p2_project_lineage_from_ir_dict_hub_focus_edges_and_bfs_cap() -> None:
    """Verify highest-degree Hub focus, 3-hop + structural edges, and <=60 node BFS truncation."""
    ir_dict: dict[str, Any] = {
        "hubs": [
            {"hub_name": "hub_alpha", "zone_id": "Z2", "business_keys": [{"table_id": "src1:t_alpha", "col_name": "alpha_id"}], "source_bindings": [{"table_id": "src1:t_alpha", "col_mappings": {"alpha_id": "alpha_id"}}]},
            {"hub_name": "hub_beta", "zone_id": "Z2", "business_keys": [{"table_id": "src1:t_beta", "col_name": "beta_id"}], "source_bindings": [{"table_id": "src1:t_beta", "col_mappings": {"beta_id": "beta_id"}}]},
        ],
        "links": [{"link_name": "lnk_alpha_beta", "link_kind": "STANDARD", "zone_id": "Z2", "participants": [{"hub_name": "hub_alpha"}, {"hub_name": "hub_beta"}]}],
        "satellites": [
            {"sat_name": "sat_beta_profile", "sat_kind": "STANDARD", "parent_name": "hub_beta", "zone_id": "Z2", "source_bindings": [{"table_id": "src1:t_beta", "col_mappings": {"tier": "tier"}}]},
            {"sat_name": "sat_beta_pii", "sat_kind": "PII", "parent_name": "hub_beta", "zone_id": "Z2"},
            {"sat_name": "mas_beta_roles", "sat_kind": "MAS", "parent_name": "hub_beta", "zone_id": "Z2"},
        ],
        "pit_bridges": [{"object_name": "pit_beta", "object_kind": "PIT", "root_hub": "hub_beta", "target_satellites_or_links": ["sat_beta_profile"]}],
        "information_marts": [{"view_name": "vw_beta_current", "zone_id": "Z4", "root_entity": "hub_beta", "joined_entities": ["sat_beta_profile"]}],
    }
    ont_raw: dict[str, Any] = {"concepts": [{"concept_uri": "urn:opendv:Beta", "concept_name": "Beta", "table_bindings": [{"table_id": "src1:t_beta", "col_name": "beta_id"}]}]}

    lineage = project_lineage_from_ir_dict(ir_dict, ont_raw=ont_raw)
    assert isinstance(lineage, VaultPreviewLineage) and lineage.focus_entity == "hub_beta" and not lineage.truncated and lineage.total_nodes == len(lineage.nodes)
    assert {n.node_id: n for n in lineage.nodes}["dv:hub_beta"].is_focus is True
    edge_ids = {e.edge_id for e in lineage.edges}
    for expected_edge in (
        "src:src1:t_beta->c:urn:opendv:Beta", "c:urn:opendv:Beta->dv:hub_beta", "dv:hub_beta->dv:lnk_alpha_beta",
        "dv:hub_beta->dv:sat_beta_profile", "dv:hub_beta->dv:pit_beta", "dv:pit_beta->dv:sat_beta_profile", "dv:hub_beta->dv:vw_beta_current",
    ):
        assert expected_edge in edge_ids

    focused = project_lineage_from_ir_dict(ir_dict, ont_raw=ont_raw, focus_entity="hub_alpha")
    assert focused.focus_entity == "hub_alpha" and {n.node_id: n for n in focused.nodes}["dv:hub_alpha"].is_focus is True

    big_ir: dict[str, Any] = {
        "hubs": [{"hub_name": f"hub_{i:03d}", "zone_id": "Z2", "business_keys": [{"table_id": f"src1:tbl_{i:03d}", "col_name": "id"}]} for i in range(40)],
        "satellites": [{"sat_name": f"sat_{i:03d}", "sat_kind": "STANDARD", "parent_name": f"hub_{i:03d}", "zone_id": "Z2"} for i in range(40)],
    }
    trunc = project_lineage_from_ir_dict(big_ir, max_nodes=60)
    assert len(trunc.nodes) == 60 and trunc.truncated is True and trunc.total_nodes == 120
    kept_ids = {n.node_id for n in trunc.nodes}
    assert all(e.source_node_id in kept_ids and e.target_node_id in kept_ids for e in trunc.edges)


def test_p2_build_vault_run_preview_lifecycle_filters_and_errors(tmp_path: Path) -> None:
    """Verify build_vault_run_preview 404 guards, 200 payload, zone/search filters, and paging."""
    pid = "proj-prev"
    svc, sid, tid = _init_vault_project(tmp_path, pid)
    try:
        record_run_state(svc.runtime_store, pid, _run_state("run-s4", pid, step="step4", phase="phase_b_discovery", attempt=0, turns=0, tokens=0))
        record_run_state(svc.runtime_store, pid, _run_state("run-s6", pid))
        for missing_rid in ("run-none", "run-s4", "run-s6"):
            with pytest.raises(OpenDVError) as exc_nf:
                build_vault_run_preview(svc.project_service, svc.runtime_store, pid, missing_rid)
            assert exc_nf.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        ir, _ = _ir_and_profiles(source_id=sid, table_id=tid)
        rec = DraftPreviewRecord(
            run_id="run-s6", wave_number=1, attempt=1, max_attempts=3, energy_e=4,
            v1_v6_fail_count=2, v6b_fail_count=1, v7_score=None,
            certified_ir=ir.model_dump(mode="json"), updated_at="2026-01-01T00:00:00Z",
        )
        svc.runtime_store.upsert_draft_preview(pid, "run-s6", rec.model_dump_json(), updated_at=rec.updated_at)

        full_resp = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6")
        assert full_resp.is_preview is True and full_resp.run_id == "run-s6"
        assert (full_resp.attempt, full_resp.max_attempts, full_resp.energy_e, full_resp.v1_v6_fail_count, full_resp.v6b_fail_count, full_resp.v7_score) == (1, 3, 4, 2, 1, None)
        assert sum(full_resp.zone_counts.values()) == full_resp.page.total and full_resp.lineage.focus_entity == "hub_customer"

        z2_resp = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", zone="Z2")
        assert z2_resp.page.total == full_resp.zone_counts["Z2"] and all(e.zone == "Z2" for e in z2_resp.entities)

        q_resp = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", q="hub_customer")
        assert "hub_customer" in [e.entity_name for e in q_resp.entities]
        assert all("hub_customer" in e.entity_name.lower() or "hub_customer" in (e.parent_or_hub or "").lower() or "hub_customer" in e.plain_summary.lower() for e in q_resp.entities)
        assert [e.entity_name for e in build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", q="sat_customer_pii").entities] == ["sat_customer_pii"]

        page_1 = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", limit=2, offset=0)
        page_2 = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", limit=2, offset=2)
        assert len(page_1.entities) == 2 and page_1.page.has_more is True
        assert [e.entity_name for e in page_1.entities] != [e.entity_name for e in page_2.entities]

        with pytest.raises(OpenDVError) as exc_zone:
            build_vault_run_preview(svc.project_service, svc.runtime_store, pid, "run-s6", zone="Z9")
        assert exc_zone.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    finally:
        svc.close()


def test_p3_decision_lifecycle_validation_and_error_guards(tmp_path: Path) -> None:
    """Verify create, revise (supersedes+mints ACTIVE), revoke, 409/404, placeholder leak, and PII rejection."""
    pid = "proj-dec-life"
    svc, _, tid = _init_vault_project(tmp_path, pid)
    try:
        d1 = create_modeling_decision(
            svc.project_service, pid,
            ModelingDecisionCreateReq(
                title="Canonical customer key", custom_direction="Use cust_id for hub_customer.",
                rationale="Matches enterprise master key.", risk_category="business_key",
                scope_entities=["hub_customer"], scope_tables=[tid], scope_concepts=["Customer"],
            ),
        )
        assert d1.status == "ACTIVE" and d1.origin == "manual_steward" and d1.created_wave_id == "wave-1"

        d2 = patch_modeling_decision(
            svc.project_service, pid, d1.decision_id,
            ModelingDecisionPatchReq(action="revise", custom_direction="Use composite cust_id + bkcc for hub_customer.", rationale="Multi-system alignment."),
        )
        assert d2.decision_id != d1.decision_id and d2.status == "ACTIVE" and d2.scope_entities == ["hub_customer"]
        by_id = {d.decision_id: d for d in list_modeling_decisions(svc.project_service, pid).items}
        assert by_id[d1.decision_id].status == "SUPERSEDED" and by_id[d1.decision_id].superseded_by == d2.decision_id and by_id[d2.decision_id].status == "ACTIVE"

        with pytest.raises(OpenDVError) as exc_sup:
            patch_modeling_decision(svc.project_service, pid, d1.decision_id, ModelingDecisionPatchReq(action="revoke"))
        assert exc_sup.value.error_code == ErrorCode.REVISION_CONFLICT

        d2_rev = patch_modeling_decision(svc.project_service, pid, d2.decision_id, ModelingDecisionPatchReq(action="revoke"))
        assert d2_rev.status == "REVOKED"
        with pytest.raises(OpenDVError) as exc_rev:
            patch_modeling_decision(svc.project_service, pid, d2.decision_id, ModelingDecisionPatchReq(action="revise", custom_direction="Cannot revise revoked."))
        assert exc_rev.value.error_code == ErrorCode.REVISION_CONFLICT

        with pytest.raises(OpenDVError) as exc_404:
            patch_modeling_decision(svc.project_service, pid, "dec-nonexistent", ModelingDecisionPatchReq(action="revoke"))
        assert exc_404.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        for bad_text, expected_code in (
            ("Use <MASKED_PII> column", ErrorCode.REDACTED_PLACEHOLDER_LEAK),
            ("See [REDACTED_EMAIL]", ErrorCode.REDACTED_PLACEHOLDER_LEAK),
            ("Contact alice@example.com", ErrorCode.SYNTAX_INVALID_ARGUMENT),
            ("SSN 123-45-6789", ErrorCode.SYNTAX_INVALID_ARGUMENT),
        ):
            with pytest.raises(OpenDVError) as exc_bad:
                create_modeling_decision(svc.project_service, pid, ModelingDecisionCreateReq(title="Guard check", custom_direction=bad_text))
            assert exc_bad.value.error_code == expected_code

        ev_types = {str((a.payload or {}).get("event_type")) for a in svc.project_service.list_artifacts(pid, kind=ArtifactKind.AUDIT_LOG, include_payload=True, limit=50).items}
        assert {"MODELING_DECISION_RECORDED", "MODELING_DECISION_REVISED", "MODELING_DECISION_REVOKED"}.issubset(ev_types)
    finally:
        svc.close()


def test_p3_v1_v6_vs_v6b_conflict_linking_audit_and_global_exclusion(tmp_path: Path) -> None:
    """Verify empty-scope exclusion, V1-V6 non-waivable conflicts, V6b bi-directional waiver links, and DECISION_GATE_CONFLICT_DETECTED."""
    pid = "proj-dec-conflicts"
    svc, sid, tid = _init_vault_project(tmp_path, pid)
    try:
        ir, _ = _ir_and_profiles(source_id=sid, table_id=tid)
        ir = ir.model_copy(update={"project_id": pid})
        ont = svc.get_ontology_bundle(pid).ontology

        global_dec = svc.create_modeling_decision(pid, ModelingDecisionCreateReq(title="Global naming standard", custom_direction="Prefer lowercase snake_case everywhere."))
        scoped_dec = svc.create_modeling_decision(pid, ModelingDecisionCreateReq(title="Customer PII satellite layout", custom_direction="Keep email isolated in sat_customer_pii.", scope_entities=["sat_customer_pii"]))

        v2_diag = VerifierDiagnostic(gate="V2", rule_id="DV-COL-007", severity="ERROR", entity_name="sat_customer_pii", waivable=False, message="Case-folding mismatch in hash_diff for sat_customer_pii.")
        v6b_diag = VerifierDiagnostic(gate="V6b", rule_id="DV-AP-005", severity="WARN", entity_name="sat_customer_pii", waivable=True, suggested_waiver_id="WAIV-s3test", message="Wide attribute cluster on sat_customer_pii.")
        report = VerifierReport(passed=False, v1_v6_fail_count=1, v6b_fail_count=1, v1_v6_diagnostics=[v2_diag], v6b_diagnostics=[v6b_diag], all_diagnostics=[v2_diag, v6b_diag])

        active = load_effective_active_decisions(svc.project_service, pid)
        assert attach_conflicting_decision_ids(report, ir, ontology=ont, active_decisions=active) == 2
        assert v2_diag.conflicting_decision_ids == [scoped_dec.decision_id] and v6b_diag.conflicting_decision_ids == [scoped_dec.decision_id]
        assert global_dec.decision_id not in v2_diag.conflicting_decision_ids

        view = svc.project_service.get_project_view(pid)
        persist_cegar_result(
            svc.project_service, svc.runtime_store, project_id=pid, run_id="run-uncert-conflict", policy="balanced", ontology_rev_id=view.active_ontology_rev_id,
            result=_dv_result("run-uncert-conflict", status="UNCERTIFIED_DRAFT", next_action="REPAIR_DRAFT_IR", verifier_report=report),
        )
        conflict_audits = [
            a.payload for a in svc.project_service.list_artifacts(pid, kind=ArtifactKind.AUDIT_LOG, include_payload=True, limit=50).items
            if (a.payload or {}).get("event_type") == "DECISION_GATE_CONFLICT_DETECTED"
        ]
        assert len(conflict_audits) == 1 and conflict_audits[0] is not None
        assert conflict_audits[0]["details"]["conflict_count"] == 2 and conflict_audits[0]["details"]["decision_count"] == 1

        svc.patch_modeling_decision(pid, global_dec.decision_id, ModelingDecisionPatchReq(action="revoke"))
        persist_cegar_result(
            svc.project_service, svc.runtime_store, project_id=pid, run_id="run-cert-conflict", policy="balanced", ontology_rev_id=view.active_ontology_rev_id,
            result=_dv_result("run-cert-conflict", certified_ir=ir, verifier_report=report),
        )

        waiver = svc.submit_vault_waiver(pid, WaiverSubmitReq(waiver_id="WAIV-bidir", rule_id="DV-AP-005", entity_name="sat_customer_pii", rationale="Intentional satellite grouping aligned with steward decision.", linked_decision_ids=[scoped_dec.decision_id]))
        assert waiver.linked_decision_ids == [scoped_dec.decision_id]
        dec_map = {d.decision_id: d for d in list_modeling_decisions(svc.project_service, pid).items}
        assert dec_map[scoped_dec.decision_id].linked_waiver_ids == [waiver.waiver_id]

        for wid_val, target_did, expected_err in (
            ("WAIV-miss", "dec-unknown", ErrorCode.RESOURCE_NOT_FOUND),
            ("WAIV-rev", global_dec.decision_id, ErrorCode.REVISION_CONFLICT),
        ):
            with pytest.raises(OpenDVError) as exc_w:
                svc.submit_vault_waiver(pid, WaiverSubmitReq(waiver_id=wid_val, rule_id="DV-AP-005", entity_name="sat_customer_pii", rationale="Invalid link test for decision status.", linked_decision_ids=[target_did]))
            assert exc_w.value.error_code == expected_err
    finally:
        svc.close()


def test_p3_wave_seal_auto_open_wave2_bundle_roundtrip_and_advisories_watchlist(tmp_path: Path) -> None:
    """Verify Wave 1 seal pins ONLY ACTIVE decisions, post-seal revoke opens Wave 2, bundle roundtrip+PII/v2.0 guards, and watchlist advisories."""
    pid = "proj-dec-wave"
    svc, sid, tid = _init_vault_project(tmp_path, pid)
    try:
        d_keep = svc.create_modeling_decision(pid, ModelingDecisionCreateReq(title="Keep customer natural key", custom_direction="Use cust_id for hub_customer.", scope_entities=["hub_customer"]))
        d_revoked = svc.create_modeling_decision(pid, ModelingDecisionCreateReq(title="Temporary revoked rule", custom_direction="To be revoked before seal."))
        svc.patch_modeling_decision(pid, d_revoked.decision_id, ModelingDecisionPatchReq(action="revoke"))

        ir, _ = _ir_and_profiles(source_id=sid, table_id=tid)
        ir = ir.model_copy(update={"project_id": pid})
        view_w1 = svc.project_service.get_project_view(pid)
        active_dec_env = svc.project_service.get_artifact(pid, kind=ArtifactKind.MODELING_DECISION, key=d_keep.decision_id)
        prov = compute_wave_input_provenance(svc.project_service, view_w1, "wave-1")
        assert prov.modeling_decision_rev_ids == [active_dec_env.revision_id]
        ir_payload = ir.model_dump(mode="json")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=view_w1.lease_fence_epoch,
                wave_mutations=[WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED", active_vault_ir_rev_id="ir-w1-seal")],
                artifact_writes=[ArtifactWriteOp(revision_id="ir-w1-seal", kind=ArtifactKind.VAULT_IR, key="default", wave_id="wave-1", content_sha256=sha256_jcs(ir_payload), payload=ir_payload, input_provenance=prov, metadata=RevisionMetadata(actor="agent", reason="certify w1"))],
            )
        )
        svc.project_service.seal_wave(pid, actor="human")
        assert [p.revision_id for p in svc.project_service.list_wave_pins(pid, "wave-1") if p.role == "modeling_decision"] == [active_dec_env.revision_id]

        svc.patch_modeling_decision(pid, d_keep.decision_id, ModelingDecisionPatchReq(action="revoke"))
        view_w2 = svc.project_service.get_project_view(pid)
        assert view_w2.open_wave_id == "wave-2" and view_w2.latest_sealed_wave_id == "wave-1"
        assert [d.decision_id for d in load_effective_active_decisions(svc.project_service, pid, wave_id="wave-1")] == [d_keep.decision_id]
        assert load_effective_active_decisions(svc.project_service, pid, wave_id="wave-2") == []

        d_w2 = svc.create_modeling_decision(pid, ModelingDecisionCreateReq(title="Wave 2 hash policy", custom_direction="Use canonical key ordering in wave 2.", scope_entities=["hub_customer"]))
        bundle_path, _ = export_project_bundle(svc.project_service, svc.runtime_store, pid, tmp_path / "proj-dec-wave.core.opendv.zip", mode="core_project_state")
        with zipfile.ZipFile(bundle_path, "r") as zf:
            assert "artifacts/modeling_decisions.json" in zf.namelist()
        imp_rep = import_project_bundle(svc.project_service, svc.runtime_store, bundle_path, conflict="rename")
        assert imp_rep.project_id == "proj-dec-wave-copy"
        assert [d.decision_id for d in load_effective_active_decisions(svc.project_service, imp_rep.project_id)] == [d_w2.decision_id]
        assert [d.decision_id for d in load_effective_active_decisions(svc.project_service, imp_rep.project_id, wave_id="wave-1")] == [d_keep.decision_id]

        adv_q = ClarificationQuestion(
            question_id="q-adv-watch-1", concept_name="Customer", title="Review BKCC alignment for DV-COL-007",
            prompt="Consider TIER_U3 vs shared key in future waves.", sample_rows=["C-1"], impact_if_locked="No immediate lock-in.", reversibility="REVERSIBLE",
        )
        save_cegar_result(
            svc.runtime_store, pid, "run-adv-watch",
            _dv_result("run-adv-watch", wave_number=2, certified_ir=ir, advisories=[adv_q], v8_verdict=HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE", bucket_c_watchlist=["Monitor tier code expansion"])),
        )
        record_run_state(svc.runtime_store, pid, _run_state("run-adv-watch", pid, status="COMPLETED", phase="wave_certified", tokens=100))
        guided = build_vault_guided_view(svc.project_service, svc.runtime_store, GuidedUxTranslator(), pid, run_id="run-adv-watch")
        assert len(guided.readiness_brief.watchlist) == 2
        assert any("Monitor tier code expansion" in w for w in guided.readiness_brief.watchlist)
        assert any("source key namespace" in w for w in guided.readiness_brief.watchlist)
        assert all(not contains_forbidden_jargon(w) for w in guided.readiness_brief.watchlist)

        builder = ArchiveFixtureBuilder(tmp_path / "archives")
        bad_dec = ProjectModelingDecision(
            decision_id="dec-bad-pii", status="ACTIVE", origin="manual_steward", dedup_key="general:global:bad",
            title="Bad decision", custom_direction="Contact alice@example.com for key mapping.",
            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
        ).model_dump(mode="json")
        bad_env = ArtifactEnvelope(
            revision_id="mdec-bad-1", kind=ArtifactKind.MODELING_DECISION, key="dec-bad-pii", content_sha256=sha256_jcs(bad_dec),
            payload=bad_dec, metadata=RevisionMetadata(actor="human", reason="tampered pii"), is_active=True, created_at="2026-01-01T00:00:00Z",
        ).model_dump(mode="json")
        pii_zip = builder.build_valid_bundle(
            "pii_decision.core.opendv.zip", project_id="proj-bad-dec",
            entries={**builder._base_core_entries(project_id="proj-bad-dec"), "artifacts/modeling_decisions.json": dumps_jcs_bytes([bad_env]) + b"\n"},
        )
        with pytest.raises(OpenDVError) as exc_pii_imp:
            import_project_bundle(svc.project_service, svc.runtime_store, pii_zip)
        assert exc_pii_imp.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        v20_zip = builder.build_valid_bundle("legacy_v20.core.opendv.zip", project_id="proj-legacy-v20")
        v20_rep = import_project_bundle(svc.project_service, svc.runtime_store, v20_zip)
        assert v20_rep.project_id == "proj-legacy-v20" and list_modeling_decisions(svc.project_service, "proj-legacy-v20").items == []
    finally:
        svc.close()

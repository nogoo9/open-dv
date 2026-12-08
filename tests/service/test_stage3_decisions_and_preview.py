"""Phase 2 Stage 3 service, runtime SQLite v3, progress telemetry, and preview tests."""

from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from opendv.agents._pii_redact import redact_telemetry_text
from opendv.modeling._modeling_progress import (
    _MAX_PROGRESS_FRAMES,
    _MAX_PROGRESS_PAYLOAD_BYTES,
    emit_modeling_progress,
)
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ModelingProgressPayload
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord, VaultPreviewLineage
from opendv.project.stores._sqlite_ddl import RUNTIME_USER_VERSION
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii
from opendv.service.workflows._run_adapters import ServiceRunEventSink
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.service.workflows._vault_views import build_vault_run_preview
from opendv.service.workflows._visibility_lineage import project_lineage_from_ir_dict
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


def test_p2_runtime_sqlite_v2_to_v3_migration_upsert_and_purge(tmp_path: Path) -> None:
    """Verify fresh v3 creation, ?mode=ro safety on v2, v2->v3 upgrade, O(1) upsert, and purge."""
    # 1. Fresh DB starts directly at RUNTIME_USER_VERSION == 3
    fresh_store = SqliteRuntimeStore(tmp_path / "fresh_home")
    assert fresh_store.get_draft_preview("proj-fresh", "run-1") is None
    fresh_store.upsert_draft_preview(
        "proj-fresh",
        "run-1",
        '{"run_id":"run-1","attempt":1}',
        updated_at="2026-01-01T00:00:00Z",
    )
    conn_fresh = sqlite3.connect(fresh_store.db_path)
    try:
        assert int(conn_fresh.execute("PRAGMA user_version").fetchone()[0]) == RUNTIME_USER_VERSION == 3
        tbl = conn_fresh.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='run_draft_previews'"
        ).fetchone()
        assert tbl is not None
    finally:
        conn_fresh.close()

    # 2. Existing v2 DB: ?mode=ro read returns None without mutating schema/user_version
    v2_store = SqliteRuntimeStore(tmp_path / "v2_home")
    _seed_v2_runtime_db(v2_store.db_path)
    assert v2_store.get_draft_preview("proj-a", "run-1") is None

    conn_ro_check = sqlite3.connect(v2_store.db_path)
    try:
        assert int(conn_ro_check.execute("PRAGMA user_version").fetchone()[0]) == 2
        assert (
            conn_ro_check.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_draft_previews'"
            ).fetchone()
            is None
        )
    finally:
        conn_ro_check.close()

    # 3. First write upgrades v2 -> v3 and subsequent writes overwrite the single (project_id, run_id) row
    v2_store.upsert_draft_preview(
        "proj-a",
        "run-1",
        '{"run_id":"run-1","attempt":1}',
        updated_at="2026-01-01T00:01:00Z",
    )
    v2_store.upsert_draft_preview(
        "proj-a",
        "run-1",
        '{"run_id":"run-1","attempt":2}',
        updated_at="2026-01-01T00:02:00Z",
    )
    v2_store.upsert_draft_preview(
        "proj-b",
        "run-1",
        '{"run_id":"run-1","attempt":1}',
        updated_at="2026-01-01T00:03:00Z",
    )
    assert v2_store.get_draft_preview("proj-a", "run-1") == '{"run_id":"run-1","attempt":2}'
    assert v2_store.get_draft_preview("proj-b", "run-1") == '{"run_id":"run-1","attempt":1}'

    conn_v3 = sqlite3.connect(v2_store.db_path)
    try:
        assert int(conn_v3.execute("PRAGMA user_version").fetchone()[0]) == 3
        row_count = int(
            conn_v3.execute(
                "SELECT COUNT(*) FROM run_draft_previews WHERE project_id = ? AND run_id = ?",
                ("proj-a", "run-1"),
            ).fetchone()[0]
        )
        assert row_count == 1
    finally:
        conn_v3.close()

    # 4. purge_project_runtime_state cleans only the targeted project's preview rows
    v2_store.purge_project_runtime_state("proj-a")
    assert v2_store.get_draft_preview("proj-a", "run-1") is None
    assert v2_store.get_draft_preview("proj-b", "run-1") == '{"run_id":"run-1","attempt":1}'


def test_p2_modeling_progress_payload_bounds_redaction_and_import_safety(tmp_path: Path) -> None:
    """Verify Layer-3 import safety, <=250 cap, <=8192B truncation, omitted status, and PII scrubbing."""
    # 1. Layer-3 import safety of _modeling_progress.py (only stdlib + opendv.models.*)
    repo_root = Path(__file__).resolve().parents[2]
    mod_path = repo_root / "src" / "opendv" / "modeling" / "_modeling_progress.py"
    tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
    imported_opendv: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("opendv"):
                    imported_opendv.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("opendv"):
            imported_opendv.add(node.module)
    assert imported_opendv
    assert all(mod.startswith("opendv.models.") for mod in imported_opendv), imported_opendv

    # 2. ModelingProgressPayload strictly omits "status"
    assert "status" not in ModelingProgressPayload.model_fields

    # 3. Real ServiceRunEventSink enforces <= 250 frame cap
    store = SqliteRuntimeStore(tmp_path / "prog_home")
    project_id = "proj-p2-prog"
    cap_run_id = "run-p2-cap"
    sink = ServiceRunEventSink(store, project_id)
    seq_ref = [0]
    emitted_flags = [
        emit_modeling_progress(
            sink,
            cap_run_id,
            phase="synthesis",
            stage_id="S6-02",
            attempt=1,
            max_attempts=3,
            item_kind="shard",
            item_label=f"Shard {idx}",
            completed=idx,
            total=260,
            seq_ref=seq_ref,
        )
        for idx in range(1, _MAX_PROGRESS_FRAMES + 6)
    ]
    assert emitted_flags[:_MAX_PROGRESS_FRAMES] == [True] * _MAX_PROGRESS_FRAMES
    assert emitted_flags[_MAX_PROGRESS_FRAMES:] == [False] * 5

    cap_events = store.tail_run_events(project_id, cap_run_id, since_seq=0).events
    assert len(cap_events) == _MAX_PROGRESS_FRAMES
    assert all("status" not in ev.payload for ev in cap_events)

    # 4. <= 8,192 bytes/frame truncation when recent_items + stage + item_label exceed limit
    big_run_id = "run-p2-big"
    oversized_items = [f"item_{i}_" + ("x" * 155) for i in range(50)]
    ok = emit_modeling_progress(
        sink,
        big_run_id,
        phase="gates",
        stage_id="S6-04",
        attempt=1,
        max_attempts=3,
        item_kind="gate",
        item_label="L" * 160,
        completed=1,
        total=1,
        stage="S" * 240,
        recent_items=oversized_items,
        seq_ref=[0],
    )
    assert ok is True
    big_ev = store.tail_run_events(project_id, big_run_id, since_seq=0).events[-1]
    raw_bytes = json.dumps(big_ev.payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert len(raw_bytes) <= _MAX_PROGRESS_PAYLOAD_BYTES
    assert "status" not in big_ev.payload
    validated = ModelingProgressPayload.model_validate(big_ev.payload)
    assert len(validated.recent_items) < 50

    # 5. PII & jargon redaction via _modeling_progress.py + injected sanitize_text
    pii_run_id = "run-p2-pii"

    def _service_sanitize(text: str) -> str:
        return redact_telemetry_text(scrub_jargon_and_pii(text))

    ok_pii = emit_modeling_progress(
        sink,
        pii_run_id,
        phase="v7_critic",
        stage_id="S6-04",
        attempt=1,
        max_attempts=3,
        item_kind="critic",
        item_label="Contact alice@example.com SSN 123-45-6789 <MASKED_PII>",
        completed=1,
        total=1,
        stage="Reviewing | name | ssn |\n| --- | --- |\n| Alice | 123-45-6789 | [REDACTED_EMAIL]",
        recent_items=[
            "Owner bob@corp.test phone 555-123-4567",
            "| routing | ssn |\n| --- | --- |\n| 021000021 | 987-65-4321 |",
        ],
        sanitize_text=_service_sanitize,
        seq_ref=[0],
    )
    assert ok_pii is True
    pii_ev = store.tail_run_events(project_id, pii_run_id, since_seq=0).events[-1]
    dumped = json.dumps(pii_ev.payload)
    for forbidden in (
        "alice@example.com",
        "bob@corp.test",
        "123-45-6789",
        "987-65-4321",
        "555-123-4567",
        "021000021",
        "<MASKED_PII>",
        "[REDACTED_EMAIL]",
    ):
        assert forbidden not in dumped


def test_p2_project_lineage_from_ir_dict_hub_focus_edges_and_bfs_cap() -> None:
    """Verify highest-degree Hub focus, 3-hop + structural edges, and <=60 node BFS truncation."""
    ir_dict: dict[str, Any] = {
        "hubs": [
            {
                "hub_name": "hub_alpha",
                "zone_id": "Z2",
                "business_keys": [{"table_id": "src1:t_alpha", "col_name": "alpha_id"}],
                "source_bindings": [{"table_id": "src1:t_alpha", "col_mappings": {"alpha_id": "alpha_id"}}],
            },
            {
                "hub_name": "hub_beta",
                "zone_id": "Z2",
                "business_keys": [{"table_id": "src1:t_beta", "col_name": "beta_id"}],
                "source_bindings": [{"table_id": "src1:t_beta", "col_mappings": {"beta_id": "beta_id"}}],
            },
        ],
        "links": [
            {
                "link_name": "lnk_alpha_beta",
                "link_kind": "STANDARD",
                "zone_id": "Z2",
                "participants": [{"hub_name": "hub_alpha"}, {"hub_name": "hub_beta"}],
            }
        ],
        "satellites": [
            {
                "sat_name": "sat_beta_profile",
                "sat_kind": "STANDARD",
                "parent_name": "hub_beta",
                "zone_id": "Z2",
                "source_bindings": [{"table_id": "src1:t_beta", "col_mappings": {"tier": "tier"}}],
            },
            {
                "sat_name": "sat_beta_pii",
                "sat_kind": "PII",
                "parent_name": "hub_beta",
                "zone_id": "Z2",
            },
            {
                "sat_name": "mas_beta_roles",
                "sat_kind": "MAS",
                "parent_name": "hub_beta",
                "zone_id": "Z2",
            },
        ],
        "pit_bridges": [
            {
                "object_name": "pit_beta",
                "object_kind": "PIT",
                "root_hub": "hub_beta",
                "target_satellites_or_links": ["sat_beta_profile"],
            }
        ],
        "information_marts": [
            {
                "view_name": "vw_beta_current",
                "zone_id": "Z4",
                "root_entity": "hub_beta",
                "joined_entities": ["sat_beta_profile"],
            }
        ],
    }
    ont_raw: dict[str, Any] = {
        "concepts": [
            {
                "concept_uri": "urn:opendv:Beta",
                "concept_name": "Beta",
                "table_bindings": [{"table_id": "src1:t_beta", "col_name": "beta_id"}],
            }
        ]
    }

    lineage = project_lineage_from_ir_dict(ir_dict, ont_raw=ont_raw)
    assert isinstance(lineage, VaultPreviewLineage)
    assert lineage.focus_entity == "hub_beta"
    assert lineage.truncated is False
    assert lineage.total_nodes == len(lineage.nodes)

    nodes_by_id = {n.node_id: n for n in lineage.nodes}
    assert nodes_by_id["dv:hub_beta"].is_focus is True
    edge_ids = {e.edge_id for e in lineage.edges}
    # 3-hop source -> concept -> dv
    assert "src:src1:t_beta->c:urn:opendv:Beta" in edge_ids
    assert "c:urn:opendv:Beta->dv:hub_beta" in edge_ids
    # Structural Hub/Link/Sat/PIT/Mart edges
    assert "dv:hub_beta->dv:lnk_alpha_beta" in edge_ids
    assert "dv:hub_beta->dv:sat_beta_profile" in edge_ids
    assert "dv:hub_beta->dv:pit_beta" in edge_ids
    assert "dv:pit_beta->dv:sat_beta_profile" in edge_ids
    assert "dv:hub_beta->dv:vw_beta_current" in edge_ids

    # Explicit focus_entity overrides default highest-degree Hub
    focused = project_lineage_from_ir_dict(ir_dict, ont_raw=ont_raw, focus_entity="hub_alpha")
    assert focused.focus_entity == "hub_alpha"
    assert {n.node_id: n for n in focused.nodes}["dv:hub_alpha"].is_focus is True

    # >60 node IR triggers BFS truncation with valid induced edges
    big_ir: dict[str, Any] = {
        "hubs": [
            {
                "hub_name": f"hub_{i:03d}",
                "zone_id": "Z2",
                "business_keys": [{"table_id": f"src1:tbl_{i:03d}", "col_name": "id"}],
            }
            for i in range(40)
        ],
        "satellites": [
            {
                "sat_name": f"sat_{i:03d}",
                "sat_kind": "STANDARD",
                "parent_name": f"hub_{i:03d}",
                "zone_id": "Z2",
            }
            for i in range(40)
        ],
    }
    truncated_lineage = project_lineage_from_ir_dict(big_ir, max_nodes=60)
    assert len(truncated_lineage.nodes) == 60
    assert truncated_lineage.truncated is True
    assert truncated_lineage.total_nodes == 120
    kept_ids = {n.node_id for n in truncated_lineage.nodes}
    assert all(
        e.source_node_id in kept_ids and e.target_node_id in kept_ids
        for e in truncated_lineage.edges
    )


def test_p2_build_vault_run_preview_lifecycle_filters_and_errors(tmp_path: Path) -> None:
    """Verify build_vault_run_preview 404 guards, 200 payload, zone/search filters, and paging."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "sample.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE customers (cust_id TEXT PRIMARY KEY, email TEXT)")
    conn.execute("INSERT INTO customers VALUES ('C-1', 'c1@example.com')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-prev", domain_namespace="opendv_test"))
        attached = svc.attach_source(
            "proj-prev",
            req=SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file)),
        )
        tid = svc.list_tables_index("proj-prev")[0].table_id
        ont = GraphAOntology(
            ontology_version="1",
            domain_namespace="opendv_test",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:opendv:Customer",
                    concept_name="Customer",
                    description="Customer entity",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=attached.source_id, table_id=tid, col_name="cust_id"
                        )
                    ],
                )
            ],
        )
        ont_payload = ont.model_dump(mode="json")
        view = svc.project_service.get_project_view("proj-prev")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-prev",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ont-rev-1",
                        kind=ArtifactKind.ONTOLOGY,
                        key="default",
                        wave_id=view.open_wave_id,
                        content_sha256=sha256_jcs(ont_payload),
                        payload=ont_payload,
                        metadata=RevisionMetadata(actor="human", reason="preview test seed"),
                    )
                ],
                project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-rev-1"),
            )
        )

        # 1. Unknown run_id -> RESOURCE_NOT_FOUND
        with pytest.raises(OpenDVError) as exc_missing:
            build_vault_run_preview(svc.project_service, svc.runtime_store, "proj-prev", "run-none")
        assert exc_missing.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        # 2. Non-step6 (step4) run -> RESOURCE_NOT_FOUND
        record_run_state(
            svc.runtime_store,
            "proj-prev",
            RunStateResp(
                run_id="run-s4",
                project_id="proj-prev",
                step="step4",
                status="RUNNING",
                policy="balanced",
                phase="phase_b_discovery",
                attempt=0,
                budget_turns_used=0,
                budget_tokens_used=0,
            ),
        )
        with pytest.raises(OpenDVError) as exc_s4:
            build_vault_run_preview(svc.project_service, svc.runtime_store, "proj-prev", "run-s4")
        assert exc_s4.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        # 3. Step 6 run before Attempt 1 L1 -> RESOURCE_NOT_FOUND
        record_run_state(
            svc.runtime_store,
            "proj-prev",
            RunStateResp(
                run_id="run-s6",
                project_id="proj-prev",
                step="step6",
                status="RUNNING",
                policy="balanced",
                phase="synthesis",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=50,
            ),
        )
        with pytest.raises(OpenDVError) as exc_pre_l1:
            build_vault_run_preview(svc.project_service, svc.runtime_store, "proj-prev", "run-s6")
        assert exc_pre_l1.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        # 4. Upsert Attempt 1 post-L1 DraftPreviewRecord -> 200 preview response
        ir, _ = _ir_and_profiles(source_id=attached.source_id, table_id=tid)
        rec = DraftPreviewRecord(
            run_id="run-s6",
            wave_number=1,
            attempt=1,
            max_attempts=3,
            energy_e=4,
            v1_v6_fail_count=2,
            v6b_fail_count=1,
            v7_score=None,
            certified_ir=ir.model_dump(mode="json"),
            updated_at="2026-01-01T00:00:00Z",
        )
        svc.runtime_store.upsert_draft_preview(
            "proj-prev", "run-s6", rec.model_dump_json(), updated_at=rec.updated_at
        )

        full_resp = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6"
        )
        assert full_resp.is_preview is True
        assert full_resp.run_id == "run-s6"
        assert full_resp.attempt == 1
        assert full_resp.max_attempts == 3
        assert full_resp.energy_e == 4
        assert full_resp.v1_v6_fail_count == 2
        assert full_resp.v6b_fail_count == 1
        assert full_resp.v7_score is None
        assert sum(full_resp.zone_counts.values()) == full_resp.page.total
        assert full_resp.lineage.focus_entity == "hub_customer"

        # 5. Zone filtering, search query, pagination slicing, and invalid zone rejection
        z2_resp = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6", zone="Z2"
        )
        assert z2_resp.page.total == full_resp.zone_counts["Z2"]
        assert all(ent.zone == "Z2" for ent in z2_resp.entities)

        q_resp = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6", q="hub_customer"
        )
        assert "hub_customer" in [ent.entity_name for ent in q_resp.entities]
        assert all(
            "hub_customer" in ent.entity_name.lower()
            or "hub_customer" in (ent.parent_or_hub or "").lower()
            or "hub_customer" in ent.plain_summary.lower()
            for ent in q_resp.entities
        )
        q_sat_resp = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6", q="sat_customer_pii"
        )
        assert [ent.entity_name for ent in q_sat_resp.entities] == ["sat_customer_pii"]

        page_1 = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6", limit=2, offset=0
        )
        page_2 = build_vault_run_preview(
            svc.project_service, svc.runtime_store, "proj-prev", "run-s6", limit=2, offset=2
        )
        assert len(page_1.entities) == 2
        assert page_1.page.has_more is True
        assert [e.entity_name for e in page_1.entities] != [e.entity_name for e in page_2.entities]

        with pytest.raises(OpenDVError) as exc_zone:
            build_vault_run_preview(
                svc.project_service, svc.runtime_store, "proj-prev", "run-s6", zone="Z9"
            )
        assert exc_zone.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    finally:
        svc.close()

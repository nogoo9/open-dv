"""Tests for runtime.sqlite v0..v4 -> v6 migration, pre-seal brief LRU cache, and PR 2 models/governance."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path

import pytest

from opendv.constraints import analyze_constraints
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import GraphAOntology
from opendv.models.project_spi import RunStateRecord
from opendv.models.vault_ir import BusinessKeyPart
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index
from opendv.project.spi import RuntimeCoordinationStore
from opendv.project.stores._sqlite_ddl import RUNTIME_USER_VERSION
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.scoring import evaluate_model_score
from opendv.scoring.pillars import resolve_diagnostic_governance


def _seed_legacy_runtime_db(db_path: Path, *, version: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    kinds = (
        "'run_state', 'run_checkpoint', 'attempt_snapshot', 'cegar_result', 'document_scan_pool'"
        if version >= 4
        else "'run_state', 'run_checkpoint', 'attempt_snapshot', 'cegar_result'"
    )
    stmts: list[str] = [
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
        f"CREATE TABLE run_state_records (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
        f"record_kind TEXT NOT NULL CHECK (record_kind IN ({kinds})), "
        "seq INTEGER NOT NULL DEFAULT 0, attempt_id TEXT, payload_json TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, PRIMARY KEY (project_id, run_id, record_kind, seq))",
    ]
    if version >= 2:
        stmts.extend([
            "CREATE TABLE sample_proof_cache (project_id TEXT NOT NULL, cache_key TEXT NOT NULL, "
            "wave_id TEXT NOT NULL, vault_ir_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, PRIMARY KEY (project_id, cache_key))",
            "CREATE TABLE wave_verify_receipts (project_id TEXT NOT NULL, wave_id TEXT NOT NULL, "
            "ir_sha256 TEXT NOT NULL, report_json TEXT NOT NULL, verified_at TEXT NOT NULL, "
            "PRIMARY KEY (project_id, wave_id, ir_sha256))",
        ])
    if version >= 3:
        stmts.append(
            "CREATE TABLE run_draft_previews (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
            "payload_json TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (project_id, run_id))"
        )
    for stmt in stmts:
        conn.execute(stmt)

    conn.execute(
        """
        INSERT INTO run_state_records (
            project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
        ) VALUES (?, ?, 'run_state', 0, NULL, ?, ?)
        """,
        (
            "proj-mig",
            "run-existing",
            json.dumps({"run_id": "run-existing", "status": "COMPLETED"}),
            "2026-01-01T00:00:00+00:00",
        ),
    )
    if version >= 4:
        conn.execute(
            """
            INSERT INTO run_state_records (
                project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
            ) VALUES (?, ?, 'document_scan_pool', 0, NULL, ?, ?)
            """,
            (
                "proj-mig",
                "run-docpool",
                json.dumps({"cache_key": "pool-k1"}),
                "2026-01-01T00:01:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO sample_proof_cache (
                project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "proj-mig",
                "spc-1",
                "wave-001",
                "ir-sha-1",
                '{"ok":true}',
                "2026-01-01T00:02:00+00:00",
            ),
        )
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()


def test_cold_v0_to_v5_init_and_spi_conformance(tmp_path: Path) -> None:
    """Cold runtime.sqlite initializes directly at v6 with 9 tables and LRU/shard indexes."""
    store = SqliteRuntimeStore(tmp_path / "cold")
    assert isinstance(store, RuntimeCoordinationStore)
    assert RUNTIME_USER_VERSION == 6
    assert store.get_pre_seal_brief("proj-a", "ck-missing") is None
    assert not store.db_path.exists()

    store.upsert_pre_seal_brief(
        "proj-a",
        cache_key="ck-1",
        wave_id="wave-001",
        vault_ir_sha256="ir-1",
        payload_json='{"executive_summary":"ok"}',
    )
    assert store.get_pre_seal_brief("proj-a", "ck-1") == '{"executive_summary":"ok"}'

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 6
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(tables) == 9
        assert "pre_seal_brief_cache" in tables
        assert "shard_synthesis_cache" in tables
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_pre_seal_brief_proj_lru'"
        ).fetchone()
        assert idx is not None
        idx_shard = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_shard_cache_proj_run'"
        ).fetchone()
        assert idx_shard is not None


@pytest.mark.parametrize("start_version", [1, 2, 3])
def test_runtime_sqlite_upgrades_v1_v2_v3_to_v5(tmp_path: Path, start_version: int) -> None:
    """Legacy v1..v3 runtime DBs upgrade atomically to v6 with run_state_records rebuild."""
    store = SqliteRuntimeStore(tmp_path / f"v{start_version}")
    _seed_legacy_runtime_db(store.db_path, version=start_version)

    # Read-only lookup on pre-v5 DB stays non-mutating
    assert store.get_pre_seal_brief("proj-mig", "ck-1") is None
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_ro:
        assert int(conn_ro.execute("PRAGMA user_version").fetchone()[0]) == start_version

    store.upsert_pre_seal_brief(
        "proj-mig",
        cache_key="ck-1",
        wave_id="wave-001",
        vault_ir_sha256="ir-sha",
        payload_json='{"brief":1}',
    )
    assert store.get_pre_seal_brief("proj-mig", "ck-1") == '{"brief":1}'

    # Verify v4 CHECK constraint rebuild succeeded alongside v5 brief cache
    store.upsert_run_state(
        RunStateRecord(
            project_id="proj-mig",
            run_id="run-docpool",
            record_kind="document_scan_pool",
            seq=0,
            payload_json='{"cache_key":"pool-1"}',
            updated_at="2026-01-02T00:00:00+00:00",
        )
    )
    assert store.get_run_state("proj-mig", "run-existing", "run_state") is not None
    assert store.get_run_state("proj-mig", "run-docpool", "document_scan_pool") is not None

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_v5:
        assert int(conn_v5.execute("PRAGMA user_version").fetchone()[0]) == 6
        idx = conn_v5.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_pre_seal_brief_proj_lru'"
        ).fetchone()
        assert idx is not None


def test_runtime_sqlite_upgrades_v4_to_v5_preserving_existing_rows(tmp_path: Path) -> None:
    """v4 -> v6 migration preserves run_state_records and sample_proof_cache without rebuild."""
    store = SqliteRuntimeStore(tmp_path / "v4")
    _seed_legacy_runtime_db(store.db_path, version=4)

    # Guard against accidental run_state_records rebuild during v4 -> v5 upgrade
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute(
            "CREATE TRIGGER forbid_v4_run_state_delete "
            "BEFORE DELETE ON run_state_records "
            "BEGIN SELECT RAISE(ABORT, 'unexpected run_state_records rebuild'); END;"
        )
        conn.commit()

    assert store.get_pre_seal_brief("proj-mig", "ck-v4") is None
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_ro:
        assert int(conn_ro.execute("PRAGMA user_version").fetchone()[0]) == 4

    store.upsert_pre_seal_brief(
        "proj-mig",
        cache_key="ck-v4",
        wave_id="wave-001",
        vault_ir_sha256="ir-sha-v4",
        payload_json='{"brief":"v4->v5"}',
    )
    assert store.get_pre_seal_brief("proj-mig", "ck-v4") == '{"brief":"v4->v5"}'
    assert store.get_sample_proof("proj-mig", "spc-1") == '{"ok":true}'
    preserved_state = store.get_run_state("proj-mig", "run-existing", "run_state")
    assert preserved_state is not None and "COMPLETED" in preserved_state.payload_json
    preserved_pool = store.get_run_state("proj-mig", "run-docpool", "document_scan_pool")
    assert preserved_pool is not None and "pool-k1" in preserved_pool.payload_json

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_v5:
        assert int(conn_v5.execute("PRAGMA user_version").fetchone()[0]) == 6
        assert conn_v5.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='shard_synthesis_cache'"
        ).fetchone() is not None


def test_pre_seal_brief_lru_eviction_and_purge_isolation(tmp_path: Path) -> None:
    """Per-project 32-entry LRU prunes oldest rows without affecting other projects, and purge clears."""
    store = SqliteRuntimeStore(tmp_path / "lru")

    with pytest.raises(OpenDVError) as exc_invalid:
        store.upsert_pre_seal_brief(
            "proj-a",
            cache_key="bad",
            wave_id="wave-001",
            vault_ir_sha256="ir-0",
            payload_json="{}",
            max_entries_per_project=0,
        )
    assert exc_invalid.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    store.upsert_pre_seal_brief(
        "proj-b",
        cache_key="pb-1",
        wave_id="wave-001",
        vault_ir_sha256="ir-b",
        payload_json='{"b":1}',
    )
    store.upsert_pre_seal_brief(
        "proj-b",
        cache_key="pb-2",
        wave_id="wave-001",
        vault_ir_sha256="ir-b",
        payload_json='{"b":2}',
    )

    for idx in range(35):
        store.upsert_pre_seal_brief(
            "proj-a",
            cache_key=f"ck-{idx:02d}",
            wave_id="wave-001",
            vault_ir_sha256="ir-a",
            payload_json=json.dumps({"idx": idx}),
        )

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        cnt_a = int(
            conn.execute(
                "SELECT COUNT(*) FROM pre_seal_brief_cache WHERE project_id = 'proj-a'"
            ).fetchone()[0]
        )
        cnt_b = int(
            conn.execute(
                "SELECT COUNT(*) FROM pre_seal_brief_cache WHERE project_id = 'proj-b'"
            ).fetchone()[0]
        )
        assert cnt_a == 32
        assert cnt_b == 2

        # Assign distinct explicit timestamps so we verify true updated_at LRU eviction on refresh
        keys_a = [
            str(r[0])
            for r in conn.execute(
                "SELECT cache_key FROM pre_seal_brief_cache "
                "WHERE project_id = 'proj-a' ORDER BY cache_key ASC"
            ).fetchall()
        ]
        for rank, key in enumerate(keys_a):
            conn.execute(
                "UPDATE pre_seal_brief_cache SET updated_at = ? "
                "WHERE project_id = 'proj-a' AND cache_key = ?",
                (f"2026-01-01T00:{rank:02d}:00+00:00", key),
            )
        conn.commit()

    # Refresh the oldest remaining key (rank 0) and insert one new key -> rank 1 must be evicted
    oldest_key, second_oldest_key = keys_a[0], keys_a[1]
    store.upsert_pre_seal_brief(
        "proj-a",
        cache_key=oldest_key,
        wave_id="wave-001",
        vault_ir_sha256="ir-a",
        payload_json='{"refreshed":true}',
    )
    store.upsert_pre_seal_brief(
        "proj-a",
        cache_key="ck-fresh",
        wave_id="wave-001",
        vault_ir_sha256="ir-a",
        payload_json='{"fresh":true}',
    )
    assert store.get_pre_seal_brief("proj-a", oldest_key) == '{"refreshed":true}'
    assert store.get_pre_seal_brief("proj-a", second_oldest_key) is None
    assert store.get_pre_seal_brief("proj-a", "ck-fresh") == '{"fresh":true}'
    assert store.get_pre_seal_brief("proj-b", "pb-1") == '{"b":1}'

    # Purge proj-a removes all its brief rows while leaving proj-b untouched
    store.purge_project_runtime_state("proj-a")
    assert store.get_pre_seal_brief("proj-a", oldest_key) is None
    assert store.get_pre_seal_brief("proj-a", "ck-fresh") is None
    assert store.get_pre_seal_brief("proj-b", "pb-1") == '{"b":1}'
    assert store.get_pre_seal_brief("proj-b", "pb-2") == '{"b":2}'


def _two_tier3_hubs_ir() -> CertifiedVaultIR:
    hints = PhysicalLayoutHints()
    return CertifiedVaultIR(
        project_id="proj-gov",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_a",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_a",
                        col_name="a_id",
                        source_id="src_1",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="SRC1",
                    )
                ],
                physical_hints=hints,
            ),
            CertifiedHubSpec(
                hub_name="hub_b",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_b",
                        col_name="b_id",
                        source_id="src_1",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="SRC1",
                    )
                ],
                physical_hints=hints,
            ),
        ],
    )


def test_entity_scoped_and_legacy_brk_scope_governance_parity() -> None:
    """constraints/ and scoring/ enforce identical entity_scoped precedence and legacy_brk_scope fallback."""
    ir = _two_tier3_hubs_ir()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="test")
    idx = build_vault_signal_index(ir, (), ont)
    diags = [
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-003",
            severity="ERROR",
            entity_name="hub_a",
            waivable=True,
            message="Local BK on hub_a",
        ),
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-003",
            severity="ERROR",
            entity_name="hub_b",
            waivable=True,
            message="Local BK on hub_b",
        ),
    ]

    # 1. Entity-scoped assumption governs ONLY hub_a; hub_b stays ACTIVE
    ha_scoped = HorizonAssumptionSpec(
        assumption_id="ha-scoped-a",
        brk_code="BRK-01",
        title="Accept hub_a local BK",
        notes="Scoped to hub_a only",
        steward_decision="ACCEPT",
        entity_names=["hub_a"],
    )
    con_scoped = analyze_constraints(
        ir,
        ontology=ont,
        horizon_assumptions=[ha_scoped],
        verifier_diagnostics=diags,
        has_symbolic_verifier=True,
    )
    by_entity = {
        f.entity_name: f for f in con_scoped.findings if f.rule_id == "CON-HUB-001"
    }
    assert by_entity["hub_a"].governance_status == "ACCEPTED"
    assert by_entity["hub_a"].assumption_scope_tag == "entity_scoped"
    assert by_entity["hub_a"].assumption_id == "ha-scoped-a"
    assert by_entity["hub_b"].governance_status == "ACTIVE"
    assert by_entity["hub_b"].assumption_scope_tag is None

    assert resolve_diagnostic_governance(
        diags[0], justifications=(), ontology_waivers=(), horizon_assumptions=[ha_scoped]
    ) == ("ACCEPTED", "entity_scoped")
    assert resolve_diagnostic_governance(
        diags[1], justifications=(), ontology_waivers=(), horizon_assumptions=[ha_scoped]
    ) == ("ACTIVE", None)

    score_scoped = evaluate_model_score(
        ir,
        idx,
        con_scoped,
        verifier_diagnostics=diags,
        horizon_assumptions=[ha_scoped],
        has_symbolic_verifier=True,
    )
    assert score_scoped.accepted_count == 1
    assert score_scoped.legacy_brk_scope_count == 0
    ded_scoped = {d.entity_name: d for d in score_scoped.deductions}
    assert ded_scoped["hub_a"].governance_status == "ACCEPTED"
    assert ded_scoped["hub_a"].assumption_scope_tag == "entity_scoped"
    assert ded_scoped["hub_a"].points_deducted == 0.0
    assert ded_scoped["hub_b"].governance_status == "ACTIVE"
    assert ded_scoped["hub_b"].points_deducted == 15.0

    # 2. When both entity-scoped and legacy empty-entity_names exist, entity_scoped takes precedence
    ha_legacy = HorizonAssumptionSpec(
        assumption_id="ha-legacy",
        brk_code="BRK-01",
        title="Legacy broad accept",
        notes="Empty entity_names",
        steward_decision="ACCEPT",
        entity_names=[],
    )
    con_both = analyze_constraints(
        ir,
        ontology=ont,
        horizon_assumptions=[ha_legacy, ha_scoped],
        verifier_diagnostics=diags,
        has_symbolic_verifier=True,
    )
    by_entity_both = {
        f.entity_name: f for f in con_both.findings if f.rule_id == "CON-HUB-001"
    }
    assert by_entity_both["hub_a"].assumption_id == "ha-scoped-a"
    assert by_entity_both["hub_a"].assumption_scope_tag == "entity_scoped"
    assert by_entity_both["hub_b"].assumption_id == "ha-legacy"
    assert by_entity_both["hub_b"].assumption_scope_tag == "legacy_brk_scope"

    score_both = evaluate_model_score(
        ir,
        idx,
        con_both,
        verifier_diagnostics=diags,
        horizon_assumptions=[ha_legacy, ha_scoped],
        has_symbolic_verifier=True,
    )
    assert score_both.accepted_count == 2
    assert score_both.legacy_brk_scope_count == 1

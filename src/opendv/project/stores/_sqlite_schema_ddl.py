"""SQLite DDL constants and schema versions for `project.sqlite` and `runtime.sqlite`."""

from __future__ import annotations

from typing import Final

USER_VERSION: Final[int] = 1
RUNTIME_USER_VERSION: Final[int] = 6

PROJECT_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS projects (
        project_id TEXT PRIMARY KEY,
        domain_namespace TEXT NOT NULL,
        open_wave_id TEXT,
        latest_sealed_wave_id TEXT,
        active_ontology_rev_id TEXT,
        active_vault_ir_rev_id TEXT,
        settings_snapshot_json TEXT NOT NULL,
        lease_fence_epoch INTEGER NOT NULL DEFAULT 0,
        deleting_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS waves (
        wave_id TEXT PRIMARY KEY,
        wave_number INTEGER NOT NULL UNIQUE,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'SEALED')),
        certification_status TEXT CHECK (
            certification_status IN ('CERTIFIED_FAST', 'CERTIFIED')
            OR certification_status IS NULL
        ),
        ontology_rev_id TEXT,
        active_vault_ir_rev_id TEXT,
        evolution_lock_rev_id TEXT,
        frozen_consent_json TEXT,
        sealed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_waves_single_open "
    "ON waves(status) WHERE status = 'OPEN'",
    """
    CREATE TABLE IF NOT EXISTS artifacts (
        seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
        revision_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        artifact_key TEXT NOT NULL,
        wave_id TEXT REFERENCES waves(wave_id) ON DELETE SET NULL,
        run_id TEXT,
        parent_rev_id TEXT,
        content_sha256 TEXT NOT NULL,
        payload_json TEXT,
        input_provenance_json TEXT,
        attachment_ref TEXT,
        metadata_json TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_artifacts_active_key
    ON artifacts(kind, artifact_key) WHERE is_active = 1
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_artifacts_kind_wave_seq
    ON artifacts(kind, wave_id, seq_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_artifacts_run_seq
    ON artifacts(run_id, seq_id) WHERE run_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_pinned_revisions (
        wave_id TEXT NOT NULL REFERENCES waves(wave_id) ON DELETE CASCADE,
        revision_id TEXT NOT NULL REFERENCES artifacts(revision_id),
        role TEXT NOT NULL,
        source_id TEXT,
        PRIMARY KEY (wave_id, revision_id, role)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_wave_pins_revision
    ON wave_pinned_revisions(revision_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_wave_pins_source
    ON wave_pinned_revisions(source_id, wave_id) WHERE source_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS sources (
        source_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        uri_or_filename TEXT NOT NULL,
        binary_sha256 TEXT,
        connector_config_json TEXT NOT NULL,
        status TEXT NOT NULL,
        table_count INTEGER NOT NULL DEFAULT 0,
        page_count INTEGER NOT NULL DEFAULT 0,
        active_profile_rev_id TEXT,
        active_doc_map_rev_id TEXT,
        tables_index_json TEXT NOT NULL,
        approved_scan_pages_json TEXT NOT NULL DEFAULT '[]',
        attached_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sources_status ON sources(status)",
    """
    CREATE TABLE IF NOT EXISTS entity_blobs (
        entity_sha256 TEXT PRIMARY KEY,
        entity_kind TEXT NOT NULL,
        entity_key TEXT NOT NULL,
        jcs_bytes BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS entity_lookup (
        revision_id TEXT NOT NULL REFERENCES artifacts(revision_id) ON DELETE CASCADE,
        entity_kind TEXT NOT NULL,
        entity_key TEXT NOT NULL,
        entity_sha256 TEXT NOT NULL REFERENCES entity_blobs(entity_sha256),
        PRIMARY KEY (revision_id, entity_kind, entity_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_entity_lookup_sha ON entity_lookup(entity_sha256)",
)

_PRE_SEAL_BRIEF_V5_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS pre_seal_brief_cache (
        project_id TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        vault_ir_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, cache_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pre_seal_brief_proj_lru
    ON pre_seal_brief_cache(project_id, updated_at)
    """,
)

_SHARD_CACHE_V6_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS shard_synthesis_cache (
        cache_key TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        cluster_id TEXT NOT NULL,
        input_sha256 TEXT NOT NULL,
        payload_jcs BLOB NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_shard_cache_proj_run "
    "ON shard_synthesis_cache(project_id, run_id)",
)

RUNTIME_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS leases (
        lease_key TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        lease_kind TEXT NOT NULL CHECK (
            lease_kind IN ('active_job_lease', 'duckdb_write', 'duckdb_export_read')
        ),
        target_id TEXT,
        holder_run_id TEXT NOT NULL,
        holder_pid INTEGER NOT NULL,
        process_start_ts INTEGER NOT NULL,
        host_id TEXT NOT NULL,
        lease_epoch INTEGER NOT NULL DEFAULT 0,
        harness_provider TEXT,
        step TEXT,
        heartbeat_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_leases_project ON leases(project_id, lease_kind)",
    """
    CREATE TABLE IF NOT EXISTS control_signals (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        signal_id TEXT NOT NULL UNIQUE,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ctrl_proj_run_seq ON control_signals(project_id, run_id, seq)",
    """
    CREATE TABLE IF NOT EXISTS run_events (
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        ts TEXT NOT NULL,
        event_type TEXT NOT NULL,
        step TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (project_id, run_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_state_records (
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        record_kind TEXT NOT NULL CHECK (
            record_kind IN (
                'run_state',
                'run_checkpoint',
                'attempt_snapshot',
                'cegar_result',
                'document_scan_pool'
            )
        ),
        seq INTEGER NOT NULL DEFAULT 0,
        attempt_id TEXT,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, run_id, record_kind, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_run_state_proj_kind
    ON run_state_records(project_id, record_kind, updated_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS sample_proof_cache (
        project_id TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        vault_ir_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, cache_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_verify_receipts (
        project_id TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        ir_sha256 TEXT NOT NULL,
        report_json TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        PRIMARY KEY (project_id, wave_id, ir_sha256)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_draft_previews (
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, run_id)
    )
    """,
    *_PRE_SEAL_BRIEF_V5_DDL,
    *_SHARD_CACHE_V6_DDL,
)

__all__ = [
    "PROJECT_DDL",
    "RUNTIME_DDL",
    "RUNTIME_USER_VERSION",
    "USER_VERSION",
    "_PRE_SEAL_BRIEF_V5_DDL",
    "_SHARD_CACHE_V6_DDL",
]

"""Layer-2 tests for entity_ddl.py, :memory: sample_proof.py & SqliteRuntimeStore migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import BusinessKeyPart, ColumnTriageEntry, DraftField
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LinkParticipantSpec,
    MartViewSpec,
    PhysicalLayoutHints,
    RefTableSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.project.stores._sqlite_ddl import (
    PROJECT_DDL,
    RUNTIME_USER_VERSION,
    USER_VERSION,
    ensure_wal_schema,
)
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.storage.prover.sample_proof import (
    run_entity_sample_proof,
    select_dependency_closed_slice,
)
from opendv.storage.sql_compiler.entity_ddl import compile_entity_scoped_sql


def _ir_and_profiles(
    source_id: str = "src1", table_id: str = "src1:customers"
) -> tuple[CertifiedVaultIR, list[SourceProfile]]:
    bronze = BronzeTableSpec(
        table_name=f"brz_{source_id}_customers",
        source_id=source_id,
        source_table_id=table_id,
        columns=[
            IRField(
                field_id=1, name="cust_id", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=2, name="email", logical_type="UTF8_STRING", nullable=True, is_pii=True
            ),
            IRField(
                field_id=3,
                name="tier_code",
                logical_type="UTF8_STRING",
                nullable=True,
                is_pii=False,
            ),
        ],
    )
    stg = StagingViewSpec(
        view_name=f"stg_{source_id}_customers",
        source_id=source_id,
        source_table_id=table_id,
        col_lineage_mappings={"cust_id": "cust_id", "email": "email", "tier_code": "tier_code"},
        hash_recipes=[
            HashRecipeSpec(
                target_col="hk_customer",
                recipe_kind="HUB_HK",
                bkcc_literal=source_id.upper(),
                source_columns=["cust_id"],
                sort_alphabetically=False,
                key_columns=["cust_id"],
            ),
            HashRecipeSpec(
                target_col="hash_diff",
                recipe_kind="SAT_HASH_DIFF",
                source_columns=["email"],
                sort_alphabetically=True,
            ),
        ],
        projected_fields=[
            IRField(
                field_id=1, name="cust_id", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=2, name="email", logical_type="UTF8_STRING", nullable=True, is_pii=True
            ),
            IRField(
                field_id=3,
                name="tier_code",
                logical_type="UTF8_STRING",
                nullable=True,
                is_pii=False,
            ),
        ],
    )
    hub = CertifiedHubSpec(
        hub_name="hub_customer",
        business_keys=[
            BusinessKeyPart(
                table_id=table_id,
                col_name="cust_id",
                source_id=source_id,
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value=source_id.upper(),
                canonical_col_name="cust_id",
            )
        ],
        key_tier="TIER_1_GLOBAL_STANDARD",
        source_bindings=[
            SourceBindingSpec(
                source_id=source_id,
                table_id=table_id,
                col_mappings={"cust_id": "cust_id"},
            )
        ],
        columns=[
            IRField(
                field_id=1,
                name="hk_customer",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=3, name="cust_id", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=4,
                name="load_dts",
                logical_type="TIMESTAMP_UTC_US",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_customer"]),
    )
    sat_pii = CertifiedSatelliteSpec(
        sat_name="sat_customer_pii",
        sat_kind="PII",
        parent_name="hub_customer",
        source_id=source_id,
        source_table_id=table_id,
        columns=[
            IRField(
                field_id=1,
                name="hk_customer",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=2,
                name="load_dts",
                logical_type="TIMESTAMP_UTC_US",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=3,
                name="hash_diff",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=5, name="email", logical_type="UTF8_STRING", nullable=True, is_pii=True
            ),
        ],
        attributes=[
            DraftField(name="email", logical_type="UTF8_STRING", nullable=True, is_pii=True)
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_customer"]),
    )
    planned_hub = CertifiedHubSpec(
        hub_name="hub_planned_future",
        key_tier="TIER_2_ENTERPRISE_SOR",
        is_planned_concept=True,
        columns=[
            IRField(
                field_id=1,
                name="hk_planned_future",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=3,
                name="load_dts",
                logical_type="TIMESTAMP_UTC_US",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
        ],
    )
    planned_lnk = CertifiedLinkSpec(
        link_name="lnk_customer_planned",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                role_name="cust",
                hub_name="hub_customer",
                fk_col_name="hk_customer",
                source_col_names=["cust_id"],
            ),
            LinkParticipantSpec(
                role_name="fut",
                hub_name="hub_planned_future",
                fk_col_name="hk_planned_future",
                source_col_names=[],
            ),
        ],
        columns=[
            IRField(
                field_id=1,
                name="hk_lnk_cust_plan",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=2,
                name="hk_customer",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=3,
                name="hk_planned_future",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=4,
                name="load_dts",
                logical_type="TIMESTAMP_UTC_US",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_lnk_cust_plan"]),
    )
    ref = RefTableSpec(
        ref_name="ref_tier_code",
        enum_uri="urn:local:TierCode",
        code_col="code",
        label_col="label",
        codes={"GOLD": "Gold Member", "STD": "Standard"},
    )
    mart = MartViewSpec(
        view_name="vw_customer_current",
        zone_id="Z4",
        view_kind="CURRENT",
        root_entity="hub_customer",
        joined_entities=["sat_customer_pii"],
        columns=[
            IRField(
                field_id=1, name="cust_id", logical_type="UTF8_STRING", nullable=False, is_pii=False
            ),
            IRField(
                field_id=2, name="email", logical_type="UTF8_STRING", nullable=True, is_pii=True
            ),
        ],
        select_exprs={"cust_id": "hub_customer.cust_id", "email": "sat_customer_pii.email"},
    )
    ir = CertifiedVaultIR(
        project_id="proj-proof",
        ontology_version="1",
        wave_number=1,
        bronze_tables=[bronze],
        staging_views=[stg],
        hubs=[hub, planned_hub],
        links=[planned_lnk],
        satellites=[sat_pii],
        reference_tables=[ref],
        information_marts=[mart],
        column_triage=[
            ColumnTriageEntry(
                table_id=table_id,
                col_name="cust_id",
                disposition="MODELED",
                target_ref="hub_customer",
            ),
            ColumnTriageEntry(
                table_id=table_id,
                col_name="email",
                disposition="MODELED",
                target_ref="sat_customer_pii",
            ),
        ],
    )
    profs = [
        SourceProfile(
            source_id=source_id,
            schema_fingerprint="sha256:sample-customers",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=table_id,
                    table_name="customers",
                    row_count_est=3,
                    columns=[
                        ColumnProfile(
                            col_name="cust_id",
                            sql_type="TEXT",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=3,
                        ),
                        ColumnProfile(
                            col_name="email",
                            sql_type="TEXT",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=3,
                            pii_tags=["EMAIL"],
                        ),
                        ColumnProfile(
                            col_name="tier_code",
                            sql_type="TEXT",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=2,
                        ),
                    ],
                )
            ],
        )
    ]
    return ir, profs


def test_compile_entity_scoped_sql_all_zones() -> None:
    ir, _ = _ir_and_profiles()

    brz = compile_entity_scoped_sql(ir, "brz_src1_customers", dialect="duckdb")
    assert "CREATE TABLE" in brz.scoped_ddl
    assert brz.scoped_dml == ""

    hub = compile_entity_scoped_sql(ir, "hub_customer", dialect="postgres")
    assert "CREATE TABLE" in hub.scoped_ddl
    assert hub.scoped_dml != ""

    sat = compile_entity_scoped_sql(ir, "sat_customer_pii", dialect="snowflake")
    assert "CREATE TABLE" in sat.scoped_ddl
    assert sat.scoped_dml != ""

    mart = compile_entity_scoped_sql(ir, "vw_customer_current", dialect="duckdb")
    assert "VIEW" in mart.scoped_ddl
    assert mart.scoped_dml == ""

    planned = compile_entity_scoped_sql(ir, "hub_planned_future", dialect="duckdb")
    assert planned.is_planned_excluded is True
    assert "PLANNED CONCEPT ONLY" in planned.scoped_ddl
    assert planned.scoped_dml == ""

    with pytest.raises(OpenDVError) as exc_info:
        compile_entity_scoped_sql(ir, "non_existent_table", dialect="duckdb")
    assert exc_info.value.error_code == ErrorCode.RESOURCE_NOT_FOUND


def test_sample_proof_bounds_and_pii_masking() -> None:
    ir, profs = _ir_and_profiles()
    res = run_entity_sample_proof(
        ir,
        profs,
        focus_entities=["hub_customer"],
        source_rows_by_table={
            "src1:customers": [
                {"cust_id": "C-001", "email": "alice@example.com", "tier_code": "GOLD"},
                {"cust_id": "-1", "email": "<PII:0123456789abcdef>", "tier_code": "STD"},
            ]
        },
        sample_data_mode="real_masked",
        max_rows_per_table=15,
        max_tables=20,
    )
    assert res.data_badge == "REAL_SAMPLE"
    assert "hub_planned_future" not in res.included_tables
    assert "lnk_customer_planned" not in res.included_tables
    for trace in res.tables:
        assert len(trace.rows) <= 15
        if "email" in trace.columns:
            assert "email" in trace.masked_cols
            for row in trace.rows:
                if row.get("email") is not None:
                    assert row["email"] == MASKED_PII_TOKEN


def test_sample_proof_fallback_synthetic_and_slice_cap() -> None:
    ir, profs = _ir_and_profiles()
    res = run_entity_sample_proof(
        ir,
        profs,
        focus_entities=["vw_customer_current"],
        source_rows_by_table=None,
        sample_data_mode="real_masked",
        max_rows_per_table=5,
        max_tables=3,
    )
    assert res.data_badge == "SYNTHETIC_EDGE"
    assert len(res.included_tables) <= 3

    tiny_slice = select_dependency_closed_slice(ir, focus_entities=["hub_customer"], max_tables=3)
    assert len(tiny_slice.included_tables) <= 3


def test_runtime_sqlite_v1_to_v2_migration_and_purge(tmp_path: Path) -> None:
    rt = SqliteRuntimeStore(tmp_path / ".opendv")
    rt.runtime_dir.mkdir(parents=True, exist_ok=True)
    # Seed a legacy v1 runtime.sqlite manually (only original 4 tables, user_version=1)
    v1_conn = sqlite3.connect(rt.db_path)
    v1_conn.execute(
        "CREATE TABLE leases (lease_key TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
        "lease_kind TEXT NOT NULL, target_id TEXT, holder_run_id TEXT NOT NULL, "
        "holder_pid INTEGER NOT NULL, process_start_ts INTEGER NOT NULL, host_id TEXT NOT NULL, "
        "lease_epoch INTEGER NOT NULL DEFAULT 0, harness_provider TEXT, step TEXT, "
        "heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL)"
    )
    v1_conn.execute(
        "CREATE TABLE control_signals (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
        "project_id TEXT NOT NULL, run_id TEXT NOT NULL, signal_id TEXT NOT NULL UNIQUE, "
        "payload_json TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    v1_conn.execute(
        "CREATE TABLE run_events (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
        "seq INTEGER NOT NULL, ts TEXT NOT NULL, event_type TEXT NOT NULL, step TEXT NOT NULL, "
        "payload_json TEXT NOT NULL, PRIMARY KEY (project_id, run_id, seq))"
    )
    v1_conn.execute(
        "CREATE TABLE run_state_records (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
        "record_kind TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 0, attempt_id TEXT, "
        "payload_json TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (project_id, run_id, record_kind, seq))"
    )
    v1_conn.execute("PRAGMA user_version = 1")
    v1_conn.commit()
    v1_conn.close()

    # Read before write returns None safely
    assert rt.get_sample_proof("proj-a", "k1") is None
    assert rt.get_verify_receipt("proj-a", "wave-001", "sha1") is None

    # Write triggers idempotent 1 -> 2 upgrade
    rt.upsert_sample_proof(
        "proj-a", cache_key="k1", wave_id="wave-001", vault_ir_sha256="sha1", payload_json='{"x":1}'
    )
    rt.upsert_verify_receipt(
        "proj-a", wave_id="wave-001", ir_sha256="sha1", report_json='{"p":true}'
    )
    assert rt.get_sample_proof("proj-a", "k1") == '{"x":1}'
    assert rt.get_verify_receipt("proj-a", "wave-001", "sha1") == '{"p":true}'

    check_conn = sqlite3.connect(rt.db_path)
    ver = int(check_conn.execute("PRAGMA user_version").fetchone()[0])
    check_conn.close()
    assert ver == RUNTIME_USER_VERSION == 4

    rt.purge_project_runtime_state("proj-a")
    assert rt.get_sample_proof("proj-a", "k1") is None
    assert rt.get_verify_receipt("proj-a", "wave-001", "sha1") is None

    # Verify v2 -> v3 migration on a v2 runtime.sqlite (6 tables, user_version=2)
    rt_v2 = SqliteRuntimeStore(tmp_path / ".opendv_v2")
    rt_v2.runtime_dir.mkdir(parents=True, exist_ok=True)
    v2_conn = sqlite3.connect(rt_v2.db_path)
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
        v2_conn.execute(stmt)
    v2_conn.execute("PRAGMA user_version = 2")
    v2_conn.commit()
    v2_conn.close()

    assert rt_v2.get_draft_preview("proj-b", "run-1") is None
    rt_v2.upsert_draft_preview("proj-b", "run-1", '{"run_id":"run-1"}', updated_at="2026-01-01T00:00:00Z")
    assert rt_v2.get_draft_preview("proj-b", "run-1") == '{"run_id":"run-1"}'
    v2_check = sqlite3.connect(rt_v2.db_path)
    assert int(v2_check.execute("PRAGMA user_version").fetchone()[0]) == RUNTIME_USER_VERSION == 4
    v2_check.close()
    rt_v2.purge_project_runtime_state("proj-b")
    assert rt_v2.get_draft_preview("proj-b", "run-1") is None

    # Verify durable project.sqlite USER_VERSION remains 1
    proj_conn = sqlite3.connect(":memory:")
    ensure_wal_schema(proj_conn, PROJECT_DDL, "project.sqlite")
    assert int(proj_conn.execute("PRAGMA user_version").fetchone()[0]) == USER_VERSION == 1
    proj_conn.close()

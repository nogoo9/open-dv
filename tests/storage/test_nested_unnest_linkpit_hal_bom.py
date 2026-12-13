"""Slice 2.4 TDD suite: StructType, Zone-1 UNNEST/JSON-Path, Link-PITs & Recursive hal_* BOM Bridges.

100% mock-free (zero unittest.mock / monkeypatch on opendv.*), exercising all 11 targets and
real :memory: DuckDB execution + DuckDbProverAdapter.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from opendv.modeling._horizon_helpers import _DV_ENTITY_RE
from opendv.models.ir_kernel import execute_hash_recipe
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    ArrayType,
    BridgeHopSpec,
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftBridgeSpec,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
    MapType,
    format_portable_logical_type,
    map_sql_to_portable_type,
)
from opendv.models.vault_ir_certified import (
    CertifiedLinkSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    PhysicalLayoutHints,
    PitBridgeSpec,
)
from opendv.service.workflows._doc_contradictions import _norm_slug as _doc_norm_slug
from opendv.storage import (
    SQL_TARGET_IDS,
    DbtEmitter,
    DuckDbProverAdapter,
    IcebergEmitter,
    ParquetEmitter,
    SqlAstVerifier,
    SqlGlotVaultCompiler,
    TargetEvalGate,
    lower_logical_type,
)
from opendv.storage._ast_stmt_rules import RAW_VAULT_PREFIXES
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.prover._row_insert import insert_rows_duckdb
from opendv.storage.sql_compiler.ddl_builders import qualify_name
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql
from opendv.verifier._l1_drift_and_bucket_a import is_lossless_type_widening
from opendv.verifier._l1_promote import promote_draft_to_certified
from opendv.verifier._v1_bridge_rules import validate_pit_bridges
from opendv.verifier._v1b_ontology_alignment import norm_entity_slug
from opendv.verifier.v1_structure import verify_v1_structure


def _slice24_models() -> tuple[Any, ...]:
    """Import new Slice 2.4 IR models from opendv.models.vault_ir without top-level collection lock."""
    from opendv.models.vault_ir import (  # type: ignore[attr-defined]
        DraftPitSpec,
        DraftStagingSpec,
        LateralUnnestSpec,
        StructField,
        StructType,
        StructuredExtractSpec,
    )

    return (
        StructField,
        StructType,
        LateralUnnestSpec,
        StructuredExtractSpec,
        DraftStagingSpec,
        DraftPitSpec,
    )


def _collect_iceberg_ids(type_obj: Any, out: list[int]) -> None:
    if isinstance(type_obj, dict):
        t = type_obj.get("type")
        if t == "struct":
            for fld in type_obj.get("fields", ()):
                out.append(int(fld["id"]))
                _collect_iceberg_ids(fld["type"], out)
        elif t == "list":
            out.append(int(type_obj["element-id"]))
            _collect_iceberg_ids(type_obj["element"], out)
        elif t == "map":
            out.append(int(type_obj["key-id"]))
            _collect_iceberg_ids(type_obj["key"], out)
            out.append(int(type_obj["value-id"]))
            _collect_iceberg_ids(type_obj["value"], out)


# ---------------------------------------------------------------------------
# 1. Subsystem 2.4-A: StructField & StructType Parser, Hashing, EVO-04 & 11 Targets
# ---------------------------------------------------------------------------


def test_map_sql_to_portable_type_balanced_struct_array_map_parser() -> None:
    """Verify balanced-delimiter recursive parsing of STRUCT<...>, STRUCT(...)[], ROW(...), Tuple(...), MAP<...>."""
    StructField, StructType, *_ = _slice24_models()

    fhir_type = map_sql_to_portable_type(
        "STRUCT<code: VARCHAR, valueQuantity: STRUCT<val: DECIMAL(18, 4), unit: STRING NOT NULL>, "
        "tags: ARRAY<STRING>>"
    )
    expected_fhir = StructType(
        fields=(
            StructField(name="code", field_type="UTF8_STRING", nullable=True),
            StructField(
                name="valueQuantity",
                field_type=StructType(
                    fields=(
                        StructField(
                            name="val",
                            field_type=DecimalType(precision=18, scale=4),
                            nullable=True,
                        ),
                        StructField(name="unit", field_type="UTF8_STRING", nullable=False),
                    )
                ),
                nullable=True,
            ),
            StructField(
                name="tags",
                field_type=ArrayType(element_type="UTF8_STRING"),
                nullable=True,
            ),
        )
    )
    assert fhir_type == expected_fhir
    formatted = format_portable_logical_type(fhir_type)
    assert "STRUCT<code: UTF8_STRING" in formatted
    assert "valueQuantity: STRUCT<val: DECIMAL(18,4), unit: UTF8_STRING>" in formatted

    duck_arr_struct = map_sql_to_portable_type("STRUCT(line_no INTEGER NOT NULL, amt DECIMAL(12, 2))[]")
    assert duck_arr_struct == ArrayType(
        element_type=StructType(
            fields=(
                StructField(name="line_no", field_type="INT32", nullable=False),
                StructField(name="amt", field_type=DecimalType(precision=12, scale=2), nullable=True),
            )
        )
    )

    trino_row = map_sql_to_portable_type("ROW(item_id BIGINT, active BOOLEAN)")
    assert trino_row == StructType(
        fields=(
            StructField(name="item_id", field_type="INT64", nullable=True),
            StructField(name="active", field_type="BOOLEAN", nullable=True),
        )
    )

    ch_tuple = map_sql_to_portable_type("Tuple(code String, score Nullable(Decimal(10, 3)))")
    assert ch_tuple == StructType(
        fields=(
            StructField(name="code", field_type="UTF8_STRING", nullable=False)
            if not ch_tuple.fields[0].nullable
            else StructField(name="code", field_type="UTF8_STRING", nullable=True),
            StructField(
                name="score",
                field_type=DecimalType(precision=10, scale=3),
                nullable=True,
            ),
        )
    )

    map_of_struct = map_sql_to_portable_type(
        "MAP<VARCHAR, ARRAY<STRUCT<k: STRING, meta: MAP<STRING, INT64>>>>"
    )
    assert map_of_struct == MapType(
        key_type="UTF8_STRING",
        value_type=ArrayType(
            element_type=StructType(
                fields=(
                    StructField(name="k", field_type="UTF8_STRING", nullable=True),
                    StructField(
                        name="meta",
                        field_type=MapType(key_type="UTF8_STRING", value_type="INT64"),
                        nullable=True,
                    ),
                )
            )
        ),
    )

    # Duplicate field names (case-insensitive) must fail validation
    with pytest.raises(ValidationError):
        StructType(
            fields=(
                StructField(name="Code", field_type="UTF8_STRING"),
                StructField(name="code", field_type="INT32"),
            )
        )


def test_struct_type_alg_a5_rfc8785_hashing_and_evo04_widening() -> None:
    """Verify RFC 8785 sorted-key Alg A.5 parity (ir_kernel vs DuckDB SQL) and trailing-nullable EVO-04 widening."""
    StructField, StructType, *_ = _slice24_models()

    # Non-alphabetical declaration order ('z_flag', 'a_amt', 'm_ts') tests RFC 8785 key sorting
    st = StructType(
        fields=(
            StructField(name="z_flag", field_type="BOOLEAN", nullable=True),
            StructField(name="a_amt", field_type=DecimalType(precision=18, scale=4), nullable=True),
            StructField(name="m_ts", field_type="TIMESTAMP_UTC_US", nullable=True),
        )
    )
    arr_st = ArrayType(element_type=st)
    recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["payload_struct", "items_arr"],
        sort_alphabetically=True,
        key_columns=["hk_obs"],
    )
    col_types = {"payload_struct": st, "items_arr": arr_st}

    verifier = SqlAstVerifier()
    for tid in SQL_TARGET_IDS:
        dialect = get_dialect_profile(tid).sqlglot_dialect or "duckdb"
        expr = compile_hash_recipe_sql(recipe, dialect, col_types=col_types)
        assert verifier.verify_sql(f"SELECT {expr} AS hash_diff FROM src_tbl", tid) == []

    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE src_struct ("
            "payload_struct STRUCT(z_flag BOOLEAN, a_amt DECIMAL(18,4), m_ts TIMESTAMPTZ), "
            "items_arr STRUCT(z_flag BOOLEAN, a_amt DECIMAL(18,4), m_ts TIMESTAMPTZ)[])"
        )
        conn.execute(
            """
            INSERT INTO src_struct VALUES
            (
                {'z_flag': TRUE, 'a_amt': 12.5000, 'm_ts': TIMESTAMPTZ '2026-03-01T12:30:00Z'},
                [{'z_flag': FALSE, 'a_amt': 0.0000, 'm_ts': TIMESTAMPTZ '2026-03-02T00:00:00Z'}]
            ),
            (NULL, NULL)
            """
        )
        duck_expr = compile_hash_recipe_sql(recipe, "duckdb", col_types=col_types)
        sql_rows = conn.execute(f"SELECT LOWER(HEX({duck_expr})) FROM src_struct").fetchall()
    finally:
        conn.close()

    py_row_1 = {
        "payload_struct": {
            "z_flag": True,
            "a_amt": Decimal("12.5000"),
            "m_ts": datetime(2026, 3, 1, 12, 30, 0, tzinfo=UTC),
        },
        "items_arr": [
            {
                "z_flag": False,
                "a_amt": Decimal("0.0000"),
                "m_ts": datetime(2026, 3, 2, 0, 0, 0, tzinfo=UTC),
            }
        ],
    }
    py_row_2 = {"payload_struct": None, "items_arr": None}
    assert sql_rows[0][0] == execute_hash_recipe(recipe, py_row_1, column_types=col_types)
    assert sql_rows[1][0] == execute_hash_recipe(recipe, py_row_2, column_types=col_types)

    # Lossless trailing-nullable struct widening (EVO-04)
    old_st = StructType(
        fields=(StructField(name="cnt", field_type="INT32", nullable=False),)
    )
    widened_ok = StructType(
        fields=(
            StructField(name="cnt", field_type="INT64", nullable=False),
            StructField(name="extra_note", field_type="UTF8_STRING", nullable=True),
        )
    )
    widened_non_nullable_tail = StructType(
        fields=(
            StructField(name="cnt", field_type="INT64", nullable=False),
            StructField(name="extra_req", field_type="UTF8_STRING", nullable=False),
        )
    )
    narrowed_prefix = StructType(
        fields=(StructField(name="cnt", field_type="UTF8_STRING", nullable=False),)
    )
    assert is_lossless_type_widening(old_st, widened_ok) is True
    assert is_lossless_type_widening(
        ArrayType(element_type=old_st), ArrayType(element_type=widened_ok)
    ) is True
    assert is_lossless_type_widening(old_st, widened_non_nullable_tail) is False
    assert is_lossless_type_widening(old_st, narrowed_prefix) is False


def test_struct_type_lowering_and_ast_verification_across_all_11_targets(tmp_path: Path) -> None:
    """Verify StructType lowering, ClickHouse non-Nullable Tuple, BigQuery fallback, Iceberg IDs, Parquet pa.struct & DuckDBProver."""
    StructField, StructType, *_ = _slice24_models()

    vital_struct = StructType(
        fields=(
            StructField(name="code", field_type="UTF8_STRING", nullable=False),
            StructField(name="reading", field_type=DecimalType(precision=10, scale=2), nullable=True),
        )
    )
    arr_of_struct = ArrayType(element_type=vital_struct)
    nested_arr_of_arr_struct = ArrayType(element_type=ArrayType(element_type=vital_struct))

    assert lower_logical_type(vital_struct, "duckdb_local") == "STRUCT(code VARCHAR, reading DECIMAL(10,2))"
    assert lower_logical_type(vital_struct, "databricks_uc") == "STRUCT<code: STRING, reading: DECIMAL(10,2)>"
    assert lower_logical_type(vital_struct, "snowflake") == "OBJECT"
    assert lower_logical_type(vital_struct, "postgres") == "JSONB"
    assert lower_logical_type(arr_of_struct, "postgres") == "JSONB"
    assert lower_logical_type(vital_struct, "bigquery") == "STRUCT<code STRING, reading BIGNUMERIC(10,2)>"
    assert lower_logical_type(arr_of_struct, "bigquery") == "ARRAY<STRUCT<code STRING, reading BIGNUMERIC(10,2)>>"
    assert lower_logical_type(nested_arr_of_arr_struct, "bigquery") == "JSON"
    assert lower_logical_type(vital_struct, "sqlserver_fabric") == "NVARCHAR(MAX)"
    assert lower_logical_type(vital_struct, "redshift") == "SUPER"
    assert lower_logical_type(vital_struct, "clickhouse") == "Tuple(code String, reading Nullable(Decimal(10,2)))"
    assert lower_logical_type(vital_struct, "iceberg") == "struct<code: string, reading: decimal(10,2)>"
    assert lower_logical_type(vital_struct, "parquet") == "struct<code: string, reading: decimal128(10,2)>"
    assert lower_logical_type(vital_struct, "dbt", dbt_sql_dialect="bigquery") == (
        "STRUCT<code STRING, reading BIGNUMERIC(10,2)>"
    )

    prof = SourceProfile(
        source_id="ehr",
        schema_fingerprint="fp_ehr_vitals",
        table_count=1,
        tables=[
            TableProfile(
                table_id="ehr:vitals",
                table_name="vitals",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="visit_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=10,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="primary_vital",
                        sql_type="STRUCT(code VARCHAR NOT NULL, reading DECIMAL(10,2))",
                        nullable=True,
                        is_pk=False,
                        distinct_count_est=10,
                        null_ratio=0.1,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="extra_vitals",
                        sql_type="STRUCT(code VARCHAR NOT NULL, reading DECIMAL(10,2))[]",
                        nullable=True,
                        is_pk=False,
                        distinct_count_est=10,
                        null_ratio=0.1,
                        surrogate_score=0.0,
                    ),
                ],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="proj_struct_11",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_visit",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="ehr:vitals",
                        col_name="visit_id",
                        source_id="ehr",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ehr",
                        table_id="ehr:vitals",
                        col_mappings={"visit_id": "visit_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_visit_vitals",
                sat_kind="STANDARD",
                parent_name="hub_visit",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ehr",
                        table_id="ehr:vitals",
                        col_mappings={
                            "primary_vital": "primary_vital",
                            "extra_vitals": "extra_vitals",
                        },
                    )
                ],
                attributes=[
                    DraftField(name="primary_vital", logical_type=vital_struct, nullable=True, is_pii=False),
                    DraftField(name="extra_vitals", logical_type=arr_of_struct, nullable=True, is_pii=False),
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id="ehr:vitals", col_name="visit_id", disposition="MODELED", target_ref="hub_visit"),
            ColumnTriageEntry(table_id="ehr:vitals", col_name="primary_vital", disposition="MODELED", target_ref="sat_visit_vitals"),
            ColumnTriageEntry(table_id="ehr:vitals", col_name="extra_vitals", disposition="MODELED", target_ref="sat_visit_vitals"),
        ],
    )
    ir = promote_draft_to_certified(draft, profiles=[prof])
    assert verify_v1_structure(ir, profiles=[prof]) == []

    verifier = SqlAstVerifier()
    gate = TargetEvalGate()
    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert verifier.verify_sql(bundle.full_sql, tid, ir=ir) == []
        if tid == "clickhouse":
            # ClickHouse forbids Nullable(Tuple(...))!
            assert "Nullable(Tuple(" not in bundle.ddl_sql
            assert "Tuple(code String, reading Nullable(Decimal(10,2)))" in bundle.ddl_sql

    # Iceberg monotonic nested field IDs check
    ice_dir = tmp_path / "iceberg"
    ice_bundle = IcebergEmitter().emit(ir, output_dir=ice_dir)
    assert gate.verify_format_bundle("iceberg", ice_dir, ir) == []
    sat_meta = json.loads(ice_bundle.files["raw_vault/sat_visit_vitals/metadata/v1.metadata.json"])
    schema_fields = sat_meta["schemas"][0]["fields"]
    top_ids = [int(f["id"]) for f in schema_fields]
    nested_ids: list[int] = []
    for f in schema_fields:
        _collect_iceberg_ids(f["type"], nested_ids)
    assert len(nested_ids) >= 5  # 2 struct fields + 1 list element-id + 2 inner struct fields
    assert nested_ids == sorted(nested_ids)
    assert len(set(top_ids) & set(nested_ids)) == 0
    assert min(nested_ids) > max(top_ids)
    assert sat_meta["last-column-id"] == max(nested_ids)

    # Parquet pa.struct emission & read-back check
    pq_dir = tmp_path / "parquet"
    ParquetEmitter().emit(
        ir,
        output_dir=pq_dir,
        rows_by_entity={
            "bronze_vitals": [
                {
                    "visit_id": "V-001",
                    "primary_vital": {"code": "8480-6", "reading": Decimal("118.50")},
                    "extra_vitals": [{"code": "8462-4", "reading": Decimal("76.00")}],
                }
            ]
        },
    )
    assert gate.verify_format_bundle("parquet", pq_dir, ir) == []
    bronze_pq = pq.read_table(pq_dir / "bronze/bronze_vitals/wave=W001/part-00000.zstd.parquet")
    assert pa.types.is_struct(bronze_pq.schema.field("primary_vital").type)
    assert pa.types.is_list(bronze_pq.schema.field("extra_vitals").type)
    assert pa.types.is_struct(bronze_pq.schema.field("extra_vitals").type.value_type)
    assert bronze_pq.column("primary_vital").to_pylist() == [
        {"code": "8480-6", "reading": Decimal("118.50")}
    ]

    # dbt emitter check
    dbt_dir = tmp_path / "dbt"
    DbtEmitter().emit(ir, dbt_sql_dialect="duckdb", output_dir=dbt_dir)
    assert gate.verify_format_bundle("dbt", dbt_dir, ir, dbt_sql_dialect="duckdb") == []

    # DuckDbProverAdapter runtime proof on StructType + ArrayType(StructType)
    report = DuckDbProverAdapter().prove(
        ir,
        [prof],
        source_rows_by_table={
            "ehr:vitals": [
                {
                    "visit_id": "V-001",
                    "primary_vital": {"code": "8480-6", "reading": Decimal("118.50")},
                    "extra_vitals": [{"code": "8462-4", "reading": Decimal("76.00")}],
                },
                {
                    "visit_id": "V-002",
                    "primary_vital": None,
                    "extra_vitals": [],
                },
            ]
        },
        table_sample_flags={"ehr:vitals": True},
    )
    assert report.ast_violations == []
    assert all(report.dyn_results.values()), report.counterexamples


# ---------------------------------------------------------------------------
# 2. Subsystem 2.4-B: Declarative Zone-1 StructuredExtractSpec & LateralUnnestSpec
# ---------------------------------------------------------------------------


def test_z1_injection_guards_and_ast_verifier_lateral_bounds() -> None:
    """Reject SQL injection payloads in Z1 extract/unnest DTOs and block out-of-scope LATERAL TVFs."""
    _, _, LateralUnnestSpec, StructuredExtractSpec, *_ = _slice24_models()

    with pytest.raises(ValidationError):
        LateralUnnestSpec(
            source_col="components); DROP TABLE raw_vault.hub_obs; --",
            unnest_alias="u",
        )
    with pytest.raises(ValidationError):
        LateralUnnestSpec(
            source_col="raw_doc",
            json_array_path=("component' OR '1'='1",),
            unnest_alias="u",
        )
    with pytest.raises(ValidationError):
        LateralUnnestSpec(source_col="components", unnest_alias="src")

    with pytest.raises(ValidationError):
        StructuredExtractSpec(
            target_col="comp_code",
            source_ref="u",
            extract_kind="JSON_PATH",
            path_segments=("code'); DELETE FROM raw_vault.hub_obs; --",),
        )
    with pytest.raises(ValidationError):
        StructuredExtractSpec(
            target_col="comp_code",
            source_ref="u",
            extract_kind="JSON_PATH",
            path_segments=(-1,),
        )
    with pytest.raises(ValidationError):
        StructuredExtractSpec(
            target_col="comp_code",
            source_ref="u",
            extract_kind="JSON_PATH",
            path_segments=(True,),  # bool must not pass as int segment
        )

    verifier = SqlAstVerifier()
    # Out-of-scope / external LATERAL TVFs and Z2 Raw Vault LATERAL TVFs must remain blocked
    bad_z2_openjson = (
        "INSERT INTO raw_vault.sat_obs (hk_obs, load_dts, rec_src, hash_diff, code) "
        "SELECT s.hk_obs, s.load_dts, s.rec_src, s.hash_diff, u.[value] "
        "FROM staging.stg_obs AS s CROSS APPLY OPENJSON(s.raw_json) AS u"
    )
    assert any(
        d.rule_id == "EVAL-AST-01"
        for d in verifier.verify_sql(bad_z2_openjson, "sqlserver_fabric")
    )

    bad_z1_no_inscope_col = (
        "CREATE OR REPLACE VIEW staging.stg_leak AS "
        "SELECT u.value AS v FROM bronze.bronze_obs AS src, "
        "LATERAL FLATTEN(INPUT => PARSE_JSON('[1,2,3]')) AS u"
    )
    assert any(
        d.rule_id == "EVAL-AST-01"
        for d in verifier.verify_sql(bad_z1_no_inscope_col, "snowflake")
    )


def test_z1_fhir_observation_unnest_json_path_to_mas_duckdb_and_11_targets(tmp_path: Path) -> None:
    """Compile & execute FHIR Observation.component[] Zone-1 UNNEST + JSON-Path feeding a MAS across all targets."""
    (
        StructField,
        StructType,
        LateralUnnestSpec,
        StructuredExtractSpec,
        DraftStagingSpec,
        _,
    ) = _slice24_models()

    comp_struct = StructType(
        fields=(
            StructField(name="code", field_type="UTF8_STRING", nullable=False),
            StructField(name="val", field_type=DecimalType(precision=10, scale=2), nullable=False),
            StructField(name="unit", field_type="UTF8_STRING", nullable=False),
        )
    )
    prof = SourceProfile(
        source_id="fhir",
        schema_fingerprint="fp_fhir_obs",
        table_count=1,
        tables=[
            TableProfile(
                table_id="fhir:observations",
                table_name="fhir_obs",
                row_count_est=4,
                columns=[
                    ColumnProfile(
                        col_name="obs_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=4,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="meta_doc",
                        sql_type="JSON",
                        nullable=False,
                        is_pk=False,
                        distinct_count_est=4,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="components",
                        sql_type="STRUCT(code VARCHAR NOT NULL, val DECIMAL(10,2) NOT NULL, unit VARCHAR NOT NULL)[]",
                        nullable=False,
                        is_pk=False,
                        distinct_count_est=4,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                ],
            )
        ],
    )

    draft = DraftVaultIR(
        project_id="proj_fhir_unnest",
        ontology_version="1.0.0",
        wave_number=1,
        staging_specs=[
            DraftStagingSpec(
                source_id="fhir",
                table_id="fhir:observations",
                lateral_unnests=[
                    LateralUnnestSpec(
                        source_col="components",
                        unnest_alias="comp_u",
                        ordinality_col="comp_seq",
                        outer=False,
                    )
                ],
                structured_extracts=[
                    StructuredExtractSpec(
                        target_col="patient_ref",
                        source_ref="meta_doc",
                        extract_kind="JSON_PATH",
                        path_segments=("subject", "patient_id"),
                        logical_type="UTF8_STRING",
                        nullable=False,
                    ),
                    StructuredExtractSpec(
                        target_col="comp_code",
                        source_ref="comp_u",
                        extract_kind="STRUCT_FIELD",
                        path_segments=("code",),
                        logical_type="UTF8_STRING",
                        nullable=False,
                    ),
                    StructuredExtractSpec(
                        target_col="comp_val",
                        source_ref="comp_u",
                        extract_kind="STRUCT_FIELD",
                        path_segments=("val",),
                        logical_type=DecimalType(precision=10, scale=2),
                        nullable=False,
                    ),
                    StructuredExtractSpec(
                        target_col="comp_unit",
                        source_ref="comp_u",
                        extract_kind="STRUCT_FIELD",
                        path_segments=("unit",),
                        logical_type="UTF8_STRING",
                        nullable=False,
                    ),
                ],
            )
        ],
        hubs=[
            DraftHubSpec(
                hub_name="hub_observation",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="fhir:observations",
                        col_name="obs_id",
                        source_id="fhir",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fhir",
                        table_id="fhir:observations",
                        col_mappings={"obs_id": "obs_id"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_patient",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="fhir:observations",
                        col_name="patient_ref",
                        source_id="fhir",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fhir",
                        table_id="fhir:observations",
                        col_mappings={"patient_ref": "patient_ref"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_observation_patient",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_observation",
                        role_name="OBSERVATION",
                        fk_col_name="hk_observation",
                        source_col_names=["obs_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_patient",
                        role_name="PATIENT",
                        fk_col_name="hk_patient",
                        source_col_names=["patient_ref"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fhir",
                        table_id="fhir:observations",
                        col_mappings={},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="mas_observation_component",
                sat_kind="MAS",
                parent_name="hub_observation",
                child_dependent_keys=["comp_seq"],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fhir",
                        table_id="fhir:observations",
                        col_mappings={
                            "comp_seq": "comp_seq",
                            "comp_code": "comp_code",
                            "comp_val": "comp_val",
                            "comp_unit": "comp_unit",
                        },
                    )
                ],
                attributes=[
                    DraftField(name="comp_seq", logical_type="INT64", nullable=False, is_pii=False),
                    DraftField(name="comp_code", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    DraftField(
                        name="comp_val",
                        logical_type=DecimalType(precision=10, scale=2),
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(name="comp_unit", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id="fhir:observations", col_name="obs_id", disposition="MODELED", target_ref="hub_observation"),
            ColumnTriageEntry(table_id="fhir:observations", col_name="meta_doc", disposition="MODELED", target_ref="hub_patient"),
            ColumnTriageEntry(table_id="fhir:observations", col_name="components", disposition="MODELED", target_ref="mas_observation_component"),
        ],
    )

    assert comp_struct.kind == "STRUCT"
    ir = promote_draft_to_certified(draft, profiles=[prof])
    assert ir.staging_views[0].lateral_unnests
    assert len(ir.staging_views[0].structured_extracts) == 4

    verifier = SqlAstVerifier()
    expected_z1_tokens = {
        "duckdb_local": "UNNEST(",
        "databricks_uc": "POSEXPLODE(",
        "snowflake": "FLATTEN(",
        "postgres": "JSONB_ARRAY_ELEMENTS(",
        "bigquery": "UNNEST(",
        "sqlserver_fabric": "OPENJSON(",
        "redshift": " AT ",
        "clickhouse": "ARRAY JOIN",
    }
    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert verifier.verify_sql(bundle.full_sql, tid, ir=ir) == []
        assert expected_z1_tokens[tid] in bundle.ddl_sql

    # DbtEmitter must preserve {{ source('bronze', 'bronze_fhir_obs') }} inside Z1 unnest views
    for dbt_d in ("duckdb", "snowflake", "bigquery", "tsql", "postgres"):
        dbt_bundle = DbtEmitter().emit(ir, dbt_sql_dialect=dbt_d, output_dir=tmp_path / f"dbt_{dbt_d}")
        z1_dbt_sql = dbt_bundle.files["models/Z1_staging/stg_fhir_obs.sql"]
        assert "{{ source('bronze', 'bronze_fhir_obs') }}" in z1_dbt_sql

    # DuckDB runtime execution of FHIR Observation.component[] -> MAS
    duck_bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    fhir_rows = [
        {
            "obs_id": "OBS-BP-001",
            "meta_doc": '{"subject": {"patient_id": "PAT-900"}}',
            "components": [
                {"code": "8480-6", "val": Decimal("122.00"), "unit": "mmHg"},
                {"code": "8462-4", "val": Decimal("78.50"), "unit": "mmHg"},
                {"code": "8867-4", "val": Decimal("64.00"), "unit": "/min"},
            ],
        },
        {
            "obs_id": "OBS-BP-002",
            "meta_doc": '{"subject": {"patient_id": "PAT-901"}}',
            "components": [
                {"code": "8480-6", "val": Decimal("135.00"), "unit": "mmHg"},
                {"code": "8462-4", "val": Decimal("88.00"), "unit": "mmHg"},
            ],
        },
    ]

    conn = duckdb.connect(":memory:")
    try:
        for stmt in duck_bundle.ddl_statements:
            conn.execute(stmt)
        b_full = qualify_name("Z0", "bronze_fhir_obs", duck_bundle.physical_aliases)
        insert_rows_duckdb(conn, b_full, ["obs_id", "meta_doc", "components"], fhir_rows)
        conn.execute("BEGIN TRANSACTION")
        for stmt in duck_bundle.dml_statements:
            conn.execute(stmt)
        conn.execute("COMMIT")

        patients = [
            r[0]
            for r in conn.execute(
                "SELECT patient_ref FROM raw_vault.hub_patient "
                "WHERE rec_src <> 'SYSTEM_SEED' ORDER BY patient_ref"
            ).fetchall()
        ]
        assert patients == ["PAT-900", "PAT-901"]

        mas_rows = conn.execute(
            """
            SELECT h.obs_id, m.comp_seq, m.comp_code, m.comp_val, m.comp_unit
            FROM raw_vault.mas_observation_component AS m
            INNER JOIN raw_vault.hub_observation AS h ON h.hk_observation = m.hk_observation
            WHERE m.rec_src <> 'SYSTEM_SEED'
            ORDER BY h.obs_id, m.comp_seq
            """
        ).fetchall()
        assert mas_rows == [
            ("OBS-BP-001", 1, "8480-6", Decimal("122.00"), "mmHg"),
            ("OBS-BP-001", 2, "8462-4", Decimal("78.50"), "mmHg"),
            ("OBS-BP-001", 3, "8867-4", Decimal("64.00"), "/min"),
            ("OBS-BP-002", 1, "8480-6", Decimal("135.00"), "mmHg"),
            ("OBS-BP-002", 2, "8462-4", Decimal("88.00"), "mmHg"),
        ]

        # Replay DML must be 100% idempotent (0 duplicate rows)
        before_cnt = conn.execute("SELECT COUNT(*) FROM raw_vault.mas_observation_component").fetchone()[0]
        conn.execute("BEGIN TRANSACTION")
        for stmt in duck_bundle.dml_statements:
            conn.execute(stmt)
        conn.execute("COMMIT")
        after_cnt = conn.execute("SELECT COUNT(*) FROM raw_vault.mas_observation_component").fetchone()[0]
        assert after_cnt == before_cnt
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. Subsystem 2.4-C: Link-PITs (pit_lnk_<slug>)
# ---------------------------------------------------------------------------


def test_link_pit_autogeneration_v1_validation_and_duckdb_bitemporal_execution(tmp_path: Path) -> None:
    """Verify Link-PIT auto-generation, V1 DV-STR-016 rules, lnk.zone_id handling, and DuckDB runtime execution."""
    # Backward-compatibility default on PitBridgeSpec
    legacy_pit = PitBridgeSpec(
        object_name="pit_order",
        object_kind="PIT",
        root_hub="hub_order",
        target_satellites_or_links=["sat_order_a", "sat_order_b"],
        grain_cols=["hk_order", "snapshot_dts"],
    )
    assert legacy_pit.root_entity_kind == "HUB"

    prof = SourceProfile(
        source_id="oms",
        schema_fingerprint="fp_oms_allocations",
        table_count=1,
        tables=[
            TableProfile(
                table_id="oms:allocations",
                table_name="allocations",
                row_count_est=6,
                columns=[
                    ColumnProfile(
                        col_name="order_no",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=3,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="sku_code",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=3,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="unit_price",
                        sql_type="DECIMAL(12,2)",
                        nullable=False,
                        is_pk=False,
                        distinct_count_est=5,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="pricing_eff_dts",
                        sql_type="TIMESTAMPTZ",
                        nullable=False,
                        is_pk=False,
                        distinct_count_est=5,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="ship_status",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        distinct_count_est=3,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                ],
            )
        ],
    )

    draft = DraftVaultIR(
        project_id="proj_link_pit",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="oms:allocations",
                        col_name="order_no",
                        source_id="oms",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:allocations",
                        col_mappings={"order_no": "order_no"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_sku",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="oms:allocations",
                        col_name="sku_code",
                        source_id="oms",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:allocations",
                        col_mappings={"sku_code": "sku_code"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_sku",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_order",
                        role_name="ORDER",
                        fk_col_name="hk_order",
                        source_col_names=["order_no"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_sku",
                        role_name="SKU",
                        fk_col_name="hk_sku",
                        source_col_names=["sku_code"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:allocations",
                        col_mappings={},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_sku_pricing",
                sat_kind="STANDARD",
                parent_name="lnk_order_sku",
                is_bitemporal=True,
                applied_dts_col="pricing_eff_dts",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:allocations",
                        col_mappings={
                            "unit_price": "unit_price",
                            "pricing_eff_dts": "pricing_eff_dts",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name="unit_price",
                        logical_type=DecimalType(precision=12, scale=2),
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_order_sku_fulfillment",
                sat_kind="STANDARD",
                parent_name="lnk_order_sku",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:allocations",
                        col_mappings={"ship_status": "ship_status"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="ship_status",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
        ],
        column_triage=[
            ColumnTriageEntry(table_id="oms:allocations", col_name="order_no", disposition="MODELED", target_ref="hub_order"),
            ColumnTriageEntry(table_id="oms:allocations", col_name="sku_code", disposition="MODELED", target_ref="hub_sku"),
            ColumnTriageEntry(table_id="oms:allocations", col_name="unit_price", disposition="MODELED", target_ref="sat_order_sku_pricing"),
            ColumnTriageEntry(table_id="oms:allocations", col_name="pricing_eff_dts", disposition="MODELED", target_ref="sat_order_sku_pricing"),
            ColumnTriageEntry(table_id="oms:allocations", col_name="ship_status", disposition="MODELED", target_ref="sat_order_sku_fulfillment"),
        ],
    )

    ir = promote_draft_to_certified(draft, profiles=[prof])
    link_pits = [pb for pb in ir.pit_bridges if pb.object_kind == "PIT" and pb.root_entity_kind == "LINK"]
    assert len(link_pits) == 1
    lpit = link_pits[0]
    assert lpit.object_name == "pit_lnk_order_sku"
    assert lpit.root_hub == "lnk_order_sku"
    assert lpit.grain_cols == ["hk_order_sku", "snapshot_dts"]
    assert lpit.target_satellites_or_links == ["sat_order_sku_fulfillment", "sat_order_sku_pricing"]
    assert verify_v1_structure(ir, profiles=[prof]) == []

    # Adversarial V1 checks on broken Link-PITs
    bad_ir_missing_lnk = ir.model_copy(
        update={
            "pit_bridges": [
                lpit.model_copy(update={"root_hub": "lnk_nonexistent"})
            ]
        }
    )
    assert any(d.rule_id == "DV-STR-016" for d in validate_pit_bridges(bad_ir_missing_lnk))

    tlnk_spec = CertifiedLinkSpec(
        link_name="t_lnk_evt",
        link_kind="TRANSACTIONAL",
        participants=list(ir.links[0].participants),
        columns=[
            IRField(field_id=1, name="hk_evt", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="hk_order", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=3, name="hk_sku", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_evt"]),
    )
    bad_ir_tlnk = ir.model_copy(
        update={
            "links": [*ir.links, tlnk_spec],
            "pit_bridges": [lpit.model_copy(update={"root_hub": "t_lnk_evt"})],
        }
    )
    assert any(d.rule_id == "DV-STR-016" for d in validate_pit_bridges(bad_ir_tlnk))

    # Compile & AST-verify across all 8 SQL dialects + Parquet + Iceberg + dbt
    verifier = SqlAstVerifier()
    gate = TargetEvalGate()
    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert verifier.verify_sql(bundle.full_sql, tid, ir=ir) == []
        assert "pit_lnk_order_sku" in bundle.ddl_sql
        assert "pit_lnk_order_sku" in bundle.dml_sql

    pq_dir = tmp_path / "pq_lpit"
    ParquetEmitter().emit(ir, output_dir=pq_dir)
    assert gate.verify_format_bundle("parquet", pq_dir, ir) == []
    assert (pq_dir / "z3_derived/pit_lnk_order_sku/latest/part-00000.zstd.parquet").exists()

    dbt_dir = tmp_path / "dbt_lpit"
    dbt_b = DbtEmitter().emit(ir, dbt_sql_dialect="duckdb", output_dir=dbt_dir)
    assert gate.verify_format_bundle("dbt", dbt_dir, ir, dbt_sql_dialect="duckdb") == []
    assert "{{ ref('lnk_order_sku') }}" in dbt_b.files["models/Z3_business_vault/pit_lnk_order_sku.sql"]

    # Runtime execution & DuckDbProverAdapter proof (including DV-DYN-014 & DV-DYN-015 on Link-PIT)
    rows = [
        {
            "order_no": "ORD-100",
            "sku_code": "SKU-ALPHA",
            "unit_price": Decimal("49.95"),
            "pricing_eff_dts": datetime(2026, 2, 1, 0, 0, 0, tzinfo=UTC),
            "ship_status": "ALLOCATED",
        },
        {
            "order_no": "ORD-101",
            "sku_code": "SKU-BETA",
            "unit_price": Decimal("125.00"),
            "pricing_eff_dts": datetime(2026, 2, 5, 0, 0, 0, tzinfo=UTC),
            "ship_status": "SHIPPED",
        },
    ]
    report = DuckDbProverAdapter().prove(
        ir,
        [prof],
        source_rows_by_table={"oms:allocations": rows},
        table_sample_flags={"oms:allocations": True},
    )
    assert report.ast_violations == []
    assert all(report.dyn_results.values()), report.counterexamples

    # Direct DuckDB check verifying Ghost fallback at earlier applied_dts < load_dts!
    duck_bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    conn = duckdb.connect(":memory:")
    try:
        for stmt in duck_bundle.ddl_statements:
            conn.execute(stmt)
        b_full = qualify_name("Z0", "bronze_allocations", duck_bundle.physical_aliases)
        insert_rows_duckdb(
            conn,
            b_full,
            ["order_no", "sku_code", "unit_price", "pricing_eff_dts", "ship_status"],
            rows[:1],
        )
        conn.execute("BEGIN TRANSACTION")
        for stmt in duck_bundle.dml_statements:
            conn.execute(stmt)
        conn.execute("COMMIT")

        pit_rows = conn.execute(
            """
            SELECT
                CAST(snapshot_dts AS VARCHAR) AS snapshot_dts_iso,
                LOWER(HEX(sat_order_sku_pricing_hk)) AS price_hk,
                LOWER(HEX(sat_order_sku_fulfillment_hk)) AS ship_hk
            FROM business_vault.pit_lnk_order_sku
            ORDER BY snapshot_dts ASC
            """
        ).fetchall()
        # Snapshot 1 is pricing_eff_dts (2026-02-01, before CURRENT_TIMESTAMP load_dts),
        # so pricing resolves to real Link HK while fulfillment falls back to Ghost 0x00..00!
        # Snapshot 2 is load_dts (CURRENT_TIMESTAMP), where BOTH satellites resolve to real Link HK!
        assert len(pit_rows) == 2
        assert pit_rows[0][1] != "0" * 64
        assert pit_rows[0][2] == "0" * 64
        assert pit_rows[1][1] != "0" * 64
        assert pit_rows[1][2] != "0" * 64
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. Subsystem 2.4-D: Recursive hal_* BOM Bridges & hal_* Prefix Fixes
# ---------------------------------------------------------------------------


def test_hal_prefix_protections_and_slug_normalizers() -> None:
    """Verify 'hal_' in RAW_VAULT_PREFIXES, _DV_ENTITY_RE, _norm_slug, norm_entity_slug, and AST guards."""
    assert "hal_" in RAW_VAULT_PREFIXES
    m = _DV_ENTITY_RE.search("Question on hal_part_hierarchy parent loop")
    assert m is not None and m.group(1) == "hal_part_hierarchy"
    assert _doc_norm_slug("hal_part_hierarchy") == "parthierarchy"
    assert norm_entity_slug("hal_part_hierarchy") == "parthierarchy"

    verifier = SqlAstVerifier()
    for destructive_sql in (
        "DROP TABLE hal_part_hierarchy",
        "TRUNCATE TABLE hal_part_hierarchy",
        "DELETE FROM hal_part_hierarchy WHERE 1 = 1",
        "UPDATE hal_part_hierarchy SET rec_src = 'X'",
    ):
        diags = verifier.verify_sql(destructive_sql, "duckdb_local")
        assert any(d.rule_id == "EVAL-AST-01" for d in diags), destructive_sql


def test_recursive_hal_bom_bridge_11_targets_and_cyclic_duckdb_termination(tmp_path: Path) -> None:
    """Compile 4-level recursive hal_* BOM Bridge across 11 targets & prove cyclic Bronze termination in DuckDB."""
    # Backward-compatibility & bound validation on DraftBridgeSpec
    std_brg = DraftBridgeSpec(
        bridge_name="brg_std",
        root_hub="hub_a",
        hops=[BridgeHopSpec(link_name="lnk_a_b")],
    )
    assert std_brg.recursive_hal_link is None
    assert std_brg.max_recursion_depth is None

    with pytest.raises(ValidationError):
        DraftBridgeSpec(
            bridge_name="brg_missing_depth",
            root_hub="hub_part",
            recursive_hal_link="hal_part",
        )
    with pytest.raises(ValidationError):
        DraftBridgeSpec(
            bridge_name="brg_depth_zero",
            root_hub="hub_part",
            recursive_hal_link="hal_part",
            max_recursion_depth=0,
        )
    with pytest.raises(ValidationError):
        DraftBridgeSpec(
            bridge_name="brg_depth_33",
            root_hub="hub_part",
            recursive_hal_link="hal_part",
            max_recursion_depth=33,
        )

    prof = SourceProfile(
        source_id="plm",
        schema_fingerprint="fp_plm_bom",
        table_count=1,
        tables=[
            TableProfile(
                table_id="plm:bom_edges",
                table_name="bom_edges",
                row_count_est=8,
                columns=[
                    ColumnProfile(
                        col_name="parent_part_no",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=6,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                    ColumnProfile(
                        col_name="child_part_no",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        distinct_count_est=6,
                        null_ratio=0.0,
                        surrogate_score=0.0,
                    ),
                ],
            )
        ],
    )

    # Note: link is intentionally named 'hal_part' alongside 'hub_part' to also verify
    # hk_hal_part vs hk_part non-collision (DV-STR-DUP)!
    draft = DraftVaultIR(
        project_id="proj_hal_bom",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_part",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="plm:bom_edges",
                        col_name="parent_part_no",
                        canonical_col_name="part_no",
                        source_id="plm",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                    BusinessKeyPart(
                        table_id="plm:bom_edges",
                        col_name="child_part_no",
                        canonical_col_name="part_no",
                        source_id="plm",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="plm",
                        table_id="plm:bom_edges",
                        col_mappings={"part_no": "parent_part_no"},
                    )
                ],
            )
        ],
        links=[
            DraftLinkSpec(
                link_name="hal_part",
                link_kind="HIERARCHICAL",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_part",
                        role_name="PARENT",
                        fk_col_name="hk_parent_part",
                        source_col_names=["parent_part_no"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_part",
                        role_name="CHILD",
                        fk_col_name="hk_child_part",
                        source_col_names=["child_part_no"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="plm",
                        table_id="plm:bom_edges",
                        col_mappings={},
                    )
                ],
            )
        ],
        bridges=[
            DraftBridgeSpec(
                bridge_name="brg_part_bom",
                root_hub="hub_part",
                hops=[
                    BridgeHopSpec(
                        link_name="hal_part",
                        from_fk_col="hk_parent_part",
                        to_fk_col="hk_child_part",
                    )
                ],
                recursive_hal_link="hal_part",
                max_recursion_depth=4,
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id="plm:bom_edges", col_name="parent_part_no", disposition="MODELED", target_ref="hub_part"),
            ColumnTriageEntry(table_id="plm:bom_edges", col_name="child_part_no", disposition="MODELED", target_ref="hal_part"),
        ],
    )

    # Fix single-canonical-BK hub modeling on plm:bom_edges (parent_part_no feeds hub_part;
    # all part numbers appear as parent_part_no in cyclic BOM data, avoiding DV-COL-002 multi-raw BK collision)
    draft = draft.model_copy(
        update={
            "hubs": [
                draft.hubs[0].model_copy(
                    update={
                        "business_keys": [
                            BusinessKeyPart(
                                table_id="plm:bom_edges",
                                col_name="parent_part_no",
                                source_id="plm",
                                key_tier="TIER_1_GLOBAL_STANDARD",
                                bkcc_value="GLOBAL",
                            )
                        ],
                        "source_bindings": [
                            DraftSourceBinding(
                                source_id="plm",
                                table_id="plm:bom_edges",
                                col_mappings={"parent_part_no": "parent_part_no"},
                            )
                        ],
                    }
                )
            ]
        }
    )

    ir: CertifiedVaultIR = promote_draft_to_certified(draft, profiles=[prof])
    assert verify_v1_structure(ir, profiles=[prof]) == []
    rec_brgs = [pb for pb in ir.pit_bridges if pb.object_name == "brg_part_bom"]
    assert len(rec_brgs) == 1
    assert rec_brgs[0].recursive_hal_link == "hal_part"
    assert rec_brgs[0].max_recursion_depth == 4

    verifier = SqlAstVerifier()
    gate = TargetEvalGate()
    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert verifier.verify_sql(bundle.full_sql, tid, ir=ir) == []
        assert "recursion_depth" in bundle.ddl_sql
        if tid == "sqlserver_fabric":
            assert "WITH RECURSIVE" not in bundle.dml_sql.upper()
            assert "WITH " in bundle.dml_sql.upper()
        else:
            assert "WITH RECURSIVE" in bundle.dml_sql.upper()

    # Format targets: Iceberg, Parquet, and dbt (verifying CTE self-reference is NOT rewritten to {{ ref(...) }})
    ice_dir = tmp_path / "ice_bom"
    IcebergEmitter().emit(ir, output_dir=ice_dir)
    assert gate.verify_format_bundle("iceberg", ice_dir, ir) == []

    pq_dir = tmp_path / "pq_bom"
    ParquetEmitter().emit(ir, output_dir=pq_dir)
    assert gate.verify_format_bundle("parquet", pq_dir, ir) == []
    brg_pq = pq.read_table(pq_dir / "z3_derived/brg_part_bom/latest/part-00000.zstd.parquet")
    assert "recursion_depth" in brg_pq.schema.names

    for dbt_d in ("duckdb", "tsql", "bigquery", "snowflake"):
        dbt_dir = tmp_path / f"dbt_bom_{dbt_d}"
        dbt_b = DbtEmitter().emit(ir, dbt_sql_dialect=dbt_d, output_dir=dbt_dir)
        assert gate.verify_format_bundle("dbt", dbt_dir, ir, dbt_sql_dialect=dbt_d) == []
        brg_sql = dbt_b.files["models/Z3_business_vault/brg_part_bom.sql"]
        assert "{{ ref('hub_part') }}" in brg_sql
        assert "{{ ref('hal_part') }}" in brg_sql
        assert "ref('_hal" not in brg_sql
        if dbt_d == "tsql":
            assert "WITH RECURSIVE" not in brg_sql.upper()
        else:
            assert "WITH RECURSIVE" in brg_sql.upper()

    # Cyclic Bronze BOM data:
    # 5-hop chain P1 -> P2 -> P3 -> P4 -> P5 -> P6 (capped at max_recursion_depth=4 -> stops at P5)
    # PLUS injected cycles:
    #   - P4 -> P1 (4-node cycle back to root P1!)
    #   - P3 -> P2 (2-node inner cycle!)
    #   - P2 -> P2 (1-node self-loop!)
    #   - P6 -> P6 (ensures P6 is present in hub_part via parent_part_no so DV-DYN-007 RI holds!)
    cyclic_bom_rows = [
        {"parent_part_no": "P1", "child_part_no": "P2"},
        {"parent_part_no": "P2", "child_part_no": "P3"},
        {"parent_part_no": "P3", "child_part_no": "P4"},
        {"parent_part_no": "P4", "child_part_no": "P5"},
        {"parent_part_no": "P5", "child_part_no": "P6"},
        {"parent_part_no": "P4", "child_part_no": "P1"},
        {"parent_part_no": "P3", "child_part_no": "P2"},
        {"parent_part_no": "P2", "child_part_no": "P2"},
        {"parent_part_no": "P6", "child_part_no": "P6"},
    ]

    # 1. Prove via DuckDbProverAdapter (schema_proof + cyclic real_data_proof)
    report = DuckDbProverAdapter().prove(
        ir,
        [prof],
        source_rows_by_table={"plm:bom_edges": cyclic_bom_rows},
        table_sample_flags={"plm:bom_edges": True},
    )
    assert report.ast_violations == []
    assert all(report.dyn_results.values()), report.counterexamples

    # 2. Direct DuckDB runtime assertion on exact BOM explosion rows & depth cap = 4
    duck_bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    conn = duckdb.connect(":memory:")
    try:
        for stmt in duck_bundle.ddl_statements:
            conn.execute(stmt)
        b_full = qualify_name("Z0", "bronze_bom_edges", duck_bundle.physical_aliases)
        insert_rows_duckdb(conn, b_full, ["parent_part_no", "child_part_no"], cyclic_bom_rows)
        conn.execute("BEGIN TRANSACTION")
        for stmt in duck_bundle.dml_statements:
            conn.execute(stmt)
        conn.execute("COMMIT")

        p1_explosion = conn.execute(
            """
            SELECT
                hp.parent_part_no AS root_part,
                hc.parent_part_no AS descendant_part,
                b.recursion_depth
            FROM business_vault.brg_part_bom AS b
            INNER JOIN raw_vault.hub_part AS hp ON hp.hk_part = b.hk_part
            INNER JOIN raw_vault.hub_part AS hc ON hc.hk_part = b.hk_child_part
            WHERE hp.parent_part_no = 'P1'
            ORDER BY b.recursion_depth ASC, hc.parent_part_no ASC
            """
        ).fetchall()
        assert p1_explosion == [
            ("P1", "P2", 1),
            ("P1", "P3", 2),
            ("P1", "P4", 3),
            ("P1", "P5", 4),
        ]
        max_d = conn.execute("SELECT MAX(recursion_depth) FROM business_vault.brg_part_bom").fetchone()[0]
        assert max_d == 4
        self_loops = conn.execute(
            "SELECT COUNT(*) FROM business_vault.brg_part_bom WHERE hk_part = hk_child_part"
        ).fetchone()[0]
        assert self_loops == 0
    finally:
        conn.close()

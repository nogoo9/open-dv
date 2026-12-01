"""Bug #3 regression tests: dialect-aware identifier quoting across all 8 targets, DuckDB, & dbt."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import duckdb
import jinja2
import sqlglot
from sqlglot import exp

from opendv.models.project import DbtSqlDialect
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    PortableLogicalType,
)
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
    PitBridgeSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.storage import (
    SQL_TARGET_IDS,
    DbtEmitter,
    DuckDbProverAdapter,
    SourceAttachment,
    SqlGlotVaultCompiler,
    TargetEvalGate,
    WaveMigrator,
    execute_readonly_query,
    materialize_duckdb_local,
)
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.prover._dyn_sat_checks import query_counterexamples
from opendv.storage.sql_compiler._dbt_esat_dml import (
    build_dbt_esat_sql,
    rewrite_dbt_vault_refs,
)
from opendv.storage.sql_compiler._ddl_common import quote_ident
from opendv.storage.sql_compiler.ddl_builders import build_mart_view_ddl
from opendv.verifier._l1_zone_builders import _q_id, build_z3_z4_specs


def _build_order_details_ir(
    *,
    wave: int = 1,
    price_type: PortableLogicalType = "INT32",
    include_extra_col: bool = False,
) -> CertifiedVaultIR:
    bronze_cols = [
        IRField(field_id=1, name="Order ID", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=2, name="Unit-Price", logical_type=price_type, nullable=True, is_pii=False),
        IRField(field_id=3, name="order", logical_type="INT32", nullable=True, is_pii=False),
        IRField(field_id=4, name='col"quote', logical_type="UTF8_STRING", nullable=True, is_pii=False),
    ]
    if include_extra_col:
        bronze_cols.append(
            IRField(field_id=5, name="Extra Note", logical_type="UTF8_STRING", nullable=True, is_pii=False)
        )

    hk_recipe = HashRecipeSpec(
        target_col="hk_order_details",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["Order ID"],
        sort_alphabetically=False,
        key_columns=["Order ID"],
    )
    hd_recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["Unit-Price", "order", 'col"quote'],
        sort_alphabetically=True,
        key_columns=["hk_order_details"],
    )
    stg = StagingViewSpec(
        view_name="stg_Order Details",
        source_id="src_nw",
        source_table_id="src_nw:Order Details",
        col_lineage_mappings={c.name: c.name for c in bronze_cols},
        hash_recipes=[hk_recipe, hd_recipe],
        projected_fields=bronze_cols,
    )
    sat_cols = [
        IRField(field_id=1, name="hk_order_details", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
        IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
        IRField(field_id=5, name="Unit-Price", logical_type=price_type, nullable=True, is_pii=False),
        IRField(field_id=6, name="order", logical_type="INT32", nullable=True, is_pii=False),
        IRField(field_id=7, name='col"quote', logical_type="UTF8_STRING", nullable=True, is_pii=False),
    ]
    if include_extra_col:
        sat_cols.append(
            IRField(field_id=8, name="Extra Note", logical_type="UTF8_STRING", nullable=True, is_pii=False)
        )

    return CertifiedVaultIR(
        project_id="proj_quoting",
        ontology_version="1.0.0",
        wave_number=wave,
        bronze_tables=[
            BronzeTableSpec(
                table_name="bronze_Order Details",
                source_id="src_nw",
                source_table_id="src_nw:Order Details",
                columns=bronze_cols,
            )
        ],
        staging_views=[stg],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_order_details",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_nw:Order Details",
                        col_name="Order ID",
                        source_id="src_nw",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_nw",
                        table_id="src_nw:Order Details",
                        col_mappings={"Order ID": "Order ID"},
                        hash_recipe=hk_recipe,
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_order_details", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=5, name="Order ID", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                hash_recipe=hk_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_order_details"]),
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_order_details_core",
                sat_kind="STANDARD",
                parent_name="hub_order_details",
                source_id="src_nw",
                source_table_id="src_nw:Order Details",
                columns=sat_cols,
                attributes=[
                    DraftField(
                        name=c.name,
                        logical_type=c.logical_type,
                        nullable=c.nullable,
                        is_pii=c.is_pii,
                    )
                    for c in sat_cols[4:]
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_nw",
                        table_id="src_nw:Order Details",
                        col_mappings={c.name: c.name for c in sat_cols[4:]},
                    )
                ],
                hash_recipe=hd_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_order_details"]),
            )
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_order_details",
                object_kind="PIT",
                zone_id="Z3",
                root_hub="hub_order_details",
                target_satellites_or_links=["sat_order_details_core"],
                grain_cols=["hk_order_details", "snapshot_dts"],
            )
        ],
        information_marts=[
            MartViewSpec(
                view_name="information_mart.vw_order_details_current",
                zone_id="Z4",
                view_kind="CURRENT",
                root_entity="hub_order_details",
                joined_entities=["sat_order_details_core"],
                columns=[
                    IRField(field_id=1, name="hk_order_details", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="Order ID", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="Unit-Price", logical_type=price_type, nullable=True, is_pii=False),
                ],
                select_exprs={
                    "hk_order_details": "hub_order_details.hk_order_details",
                    "Order ID": 'hub_order_details."Order ID"',
                    "Unit-Price": 'sat_order_details_core."Unit-Price"',
                },
            )
        ],
    )


def test_8_dialect_compilation_and_wave_migration_with_spaced_and_special_identifiers() -> None:
    """All 8 SQL dialects + WaveMigrator compile spaced/special/reserved identifiers without ParseError."""
    ir_w1 = _build_order_details_ir(wave=1, price_type="INT32", include_extra_col=False)
    ir_w2 = _build_order_details_ir(
        wave=2, price_type=DecimalType(precision=18, scale=4), include_extra_col=True
    )
    gate = TargetEvalGate()
    migrator = WaveMigrator()

    expected_bronze_quote = {
        "duckdb_local": 'bronze."bronze_Order Details"',
        "postgres": 'bronze."bronze_Order Details"',
        "snowflake": 'bronze."bronze_Order Details"',
        "redshift": 'bronze."bronze_Order Details"',
        "clickhouse": 'bronze."bronze_Order Details"',
        "databricks_uc": "bronze.`bronze_Order Details`",
        "bigquery": "bronze.`bronze_Order Details`",
        "sqlserver_fabric": "bronze.[bronze_Order Details]",
    }

    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir_w1)
        assert gate.verify_sql_ast(tid, bundle.full_sql, ir=ir_w1) == []
        assert expected_bronze_quote[tid] in bundle.ddl_sql

        dialect = get_dialect_profile(tid).sqlglot_dialect
        assert dialect is not None
        mig_stmts = migrator.compile_migration(ir_w1, ir_w2, tid)
        assert any("Extra Note" in s for s in mig_stmts)
        for stmt in mig_stmts:
            parsed = sqlglot.parse(stmt, read=dialect)
            assert all(not any(isinstance(n, exp.Command) for n in p.walk()) for p in parsed if p)


def test_live_duckdb_materialization_prover_and_dbt_for_order_details(tmp_path: Path) -> None:
    """Live DuckDB materialization, 15/15 prover, and DbtEmitter succeed on `[Order Details]`."""
    db_path = tmp_path / "northwind_quote.sqlite"
    sconn = sqlite3.connect(str(db_path))
    try:
        sconn.execute(
            'CREATE TABLE "Order Details" ('
            '"Order ID" TEXT PRIMARY KEY, "Unit-Price" INT, "order" INT, "col""quote" TEXT)'
        )
        sconn.executemany(
            'INSERT INTO "Order Details" VALUES (?, ?, ?, ?)',
            [("ORD-1", 10, 1, 'v"1'), ("ORD-2", 25, 2, 'v"2'), ("ORD-3", 40, 3, 'v"3')],
        )
        sconn.commit()
    finally:
        sconn.close()

    ir = _build_order_details_ir(wave=1)
    out_dir = tmp_path / "duckdb_out"
    resp = materialize_duckdb_local(
        ir,
        out_dir,
        [SourceAttachment(source_id="src_nw", kind="sqlite", path=db_path)],
    )
    assert resp.verified is True
    assert resp.rows_loaded == 3

    duck_file = out_dir / "proj_quoting.duckdb"
    dconn = duckdb.connect(str(duck_file), read_only=True)
    try:
        tbls = {
            (r[0], r[1])
            for r in dconn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables"
            ).fetchall()
        }
        assert ("bronze", "bronze_Order Details") in tbls
        assert ("raw_vault", "hub_order_details") in tbls
    finally:
        dconn.close()

    cnt_res = execute_readonly_query(
        duck_file, 'SELECT COUNT(*) FROM bronze."bronze_Order Details"'
    )
    assert cnt_res.rows == [[3]]

    profile = SourceProfile(
        source_id="src_nw",
        schema_fingerprint="nw_q",
        table_count=1,
        tables=[
            TableProfile(
                table_id="src_nw:Order Details",
                table_name="Order Details",
                row_count_est=3,
                columns=[
                    ColumnProfile(
                        col_name="Order ID",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=3,
                    ),
                    ColumnProfile(
                        col_name="Unit-Price",
                        sql_type="INT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=3,
                    ),
                    ColumnProfile(
                        col_name="order",
                        sql_type="INT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=3,
                    ),
                    ColumnProfile(
                        col_name='col"quote',
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=3,
                    ),
                ],
            )
        ],
    )
    rows_by_tid = {
        "src_nw:Order Details": [
            {"Order ID": "ORD-1", "Unit-Price": 10, "order": 1, 'col"quote': 'v"1'},
            {"Order ID": "ORD-2", "Unit-Price": 25, "order": 2, 'col"quote': 'v"2'},
            {"Order ID": "ORD-3", "Unit-Price": 40, "order": 3, 'col"quote': 'v"3'},
        ]
    }
    report = DuckDbProverAdapter().prove(ir, [profile], source_rows_by_table=rows_by_tid)
    assert report.ast_violations == []
    assert all(report.schema_proof_results.values()), report.counterexamples

    dbt_dir = tmp_path / "dbt_out"
    DbtEmitter().emit(ir, dbt_sql_dialect="duckdb", output_dir=dbt_dir)
    assert TargetEvalGate().verify_format_bundle("dbt", dbt_dir, ir=ir) == []
    stg_sql = (dbt_dir / "models/Z1_staging/stg_Order Details.sql").read_text(encoding="utf-8")
    assert "{{ source('bronze', 'bronze_Order Details') }}" in stg_sql


_RESERVED_KEYWORDS: tuple[str, ...] = (
    "select",
    "from",
    "where",
    "values",
    "order",
    "group",
    "user",
    "table",
    "key",
    "index",
)
_ALL_DBT_DIALECTS: tuple[DbtSqlDialect, ...] = (
    "duckdb",
    "databricks",
    "snowflake",
    "postgres",
    "bigquery",
    "tsql",
    "redshift",
    "clickhouse",
)


def _build_reserved_keywords_ir() -> CertifiedVaultIR:
    kw_cols = [
        IRField(field_id=idx, name=kw, logical_type="UTF8_STRING", nullable=(idx > 1), is_pii=False)
        for idx, kw in enumerate(_RESERVED_KEYWORDS, start=1)
    ]
    hk_recipe = HashRecipeSpec(
        target_col="hk_select",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["select"],
        sort_alphabetically=False,
        key_columns=["select"],
    )
    hd_recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=list(_RESERVED_KEYWORDS[1:]),
        sort_alphabetically=True,
        key_columns=["hk_select"],
    )
    stg = StagingViewSpec(
        view_name="stg_select",
        source_id="src_kw",
        source_table_id="src_kw:select",
        col_lineage_mappings={c.name: c.name for c in kw_cols},
        hash_recipes=[hk_recipe, hd_recipe],
        projected_fields=kw_cols,
    )
    hub_cert = CertifiedHubSpec(
        hub_name="select",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                table_id="src_kw:select",
                col_name="select",
                source_id="src_kw",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src_kw",
                table_id="src_kw:select",
                col_mappings={"select": "select"},
                hash_recipe=hk_recipe,
            )
        ],
        columns=[
            IRField(field_id=1, name="hk_select", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            IRField(field_id=5, name="select", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        hash_recipe=hk_recipe,
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_select"]),
    )
    sat_attrs = [
        DraftField(name=kw, logical_type="UTF8_STRING", nullable=True, is_pii=False)
        for kw in _RESERVED_KEYWORDS[1:]
    ]
    sat_cols = [
        IRField(field_id=1, name="hk_select", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
        IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
        *[
            IRField(field_id=idx, name=kw, logical_type="UTF8_STRING", nullable=True, is_pii=False)
            for idx, kw in enumerate(_RESERVED_KEYWORDS[1:], start=5)
        ],
    ]
    sat_cert = CertifiedSatelliteSpec(
        sat_name="values",
        sat_kind="STANDARD",
        parent_name="select",
        source_id="src_kw",
        source_table_id="src_kw:select",
        columns=sat_cols,
        attributes=sat_attrs,
        source_bindings=[
            SourceBindingSpec(
                source_id="src_kw",
                table_id="src_kw:select",
                col_mappings={kw: kw for kw in _RESERVED_KEYWORDS[1:]},
            )
        ],
        hash_recipe=hd_recipe,
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_select"]),
    )
    _, marts = build_z3_z4_specs(
        [hub_cert],
        [sat_cert],
        [],
        prior_fids={},
        hwm_map={},
    )
    # Also ensure DraftHubSpec / DraftSatelliteSpec are valid for the same keyword names.
    _ = DraftHubSpec(
        hub_name="select",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=hub_cert.business_keys,
        source_bindings=[
            DraftSourceBinding(source_id="src_kw", table_id="src_kw:select", col_mappings={"select": "select"})
        ],
    )
    _ = DraftSatelliteSpec(
        sat_name="values",
        sat_kind="STANDARD",
        parent_name="select",
        attributes=sat_attrs,
        source_bindings=[
            DraftSourceBinding(
                source_id="src_kw",
                table_id="src_kw:select",
                col_mappings={kw: kw for kw in _RESERVED_KEYWORDS[1:]},
            )
        ],
    )
    return CertifiedVaultIR(
        project_id="proj_kw",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name="bronze_select",
                source_id="src_kw",
                source_table_id="src_kw:select",
                columns=kw_cols,
            )
        ],
        staging_views=[stg],
        hubs=[hub_cert],
        satellites=[sat_cert],
        information_marts=marts,
    )


def test_sql_reserved_keywords_quoted_across_8_targets_dbt_and_duckdb(tmp_path: Path) -> None:
    """Reserved SQL keywords compile cleanly across 8 SQL targets, 8 dbt dialects, & DuckDB."""
    for kw in _RESERVED_KEYWORDS:
        assert _q_id(kw) == f'"{kw}"'
        for d in _ALL_DBT_DIALECTS:
            quoted = quote_ident(kw, d)
            assert quoted != kw, (kw, d)

    ir = _build_reserved_keywords_ir()
    gate = TargetEvalGate()

    for tid in SQL_TARGET_IDS:
        prof = get_dialect_profile(tid)
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert gate.verify_sql_ast(tid, bundle.full_sql, ir=ir) == []
        mart_ddls = build_mart_view_ddl(ir.information_marts[0], ir, prof, {})
        assert mart_ddls
        for stmt in mart_ddls:
            assert gate.verify_sql_ast(tid, stmt, ir=ir) == []

    duck_bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    rows = {
        "src_kw:select": [
            {kw: f"{kw}_v1" for kw in _RESERVED_KEYWORDS},
            {kw: f"{kw}_v2" for kw in _RESERVED_KEYWORDS},
        ]
    }
    assert (
        gate.verify_duckdb_runtime(
            ir,
            duck_bundle.ddl_sql,
            duck_bundle.dml_sql,
            source_rows_by_table=rows,
        )
        == []
    )

    for dbt_d in _ALL_DBT_DIALECTS:
        dbt_dir = tmp_path / f"dbt_{dbt_d}"
        DbtEmitter().emit(ir, dbt_sql_dialect=dbt_d, output_dir=dbt_dir)
        assert gate.verify_format_bundle("dbt", dbt_dir, ir=ir, dbt_sql_dialect=dbt_d) == []


def test_dbt_single_quote_escaping_and_eval_gate_across_8_dialects(tmp_path: Path) -> None:
    """Single-quote table/model names emit valid Jinja & pass eval_gate across all 8 dbt dialects."""
    base_ir = _build_order_details_ir(wave=1)
    bronze_sq = "bronze_Order's"
    stg_sq = "stg_Order's"
    sq_ir = base_ir.model_copy(
        update={
            "bronze_tables": [
                base_ir.bronze_tables[0].model_copy(update={"table_name": bronze_sq})
            ],
            "staging_views": [
                base_ir.staging_views[0].model_copy(update={"view_name": stg_sq})
            ],
        }
    )

    gate = TargetEvalGate()
    env = jinja2.Environment()
    for dbt_d in _ALL_DBT_DIALECTS:
        dbt_dir = tmp_path / f"dbt_sq_{dbt_d}"
        DbtEmitter().emit(sq_ir, dbt_sql_dialect=dbt_d, output_dir=dbt_dir)
        assert gate.verify_format_bundle("dbt", dbt_dir, ir=sq_ir, dbt_sql_dialect=dbt_d) == []
        stg_sql = (dbt_dir / f"models/Z1_staging/{stg_sq}.sql").read_text(encoding="utf-8")
        assert "{{ source('bronze', 'bronze_Order\\'s') }}" in stg_sql

    # Also test build_dbt_esat_sql (view + incremental + link ref) and rewrite_dbt_vault_refs
    esat_sat = CertifiedSatelliteSpec(
        sat_name="esat_order's",
        sat_kind="ESAT",
        parent_name="lnk_order's",
        source_id="src_nw",
        source_table_id="src_nw:Order Details",
        driving_keys=["Order ID"],
        columns=[
            IRField(field_id=1, name="hk_lnk_order_s", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src_nw",
                table_id="src_nw:Order Details",
                col_mappings={"Order ID": "Order ID"},
            )
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_lnk_order_s"]),
    )
    parent_lnk = CertifiedLinkSpec(
        link_name="lnk_order's",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_order_details",
                fk_col_name="hk_order_details",
                role_name="ORDER",
                source_col_names=["Order ID"],
            )
        ],
        columns=[
            IRField(field_id=1, name="hk_lnk_order_s", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="hk_order_details", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_lnk_order_s"]),
    )
    esat_ir = sq_ir.model_copy(
        update={
            "links": [parent_lnk],
            "satellites": [*sq_ir.satellites, esat_sat],
        }
    )
    prof = get_dialect_profile("duckdb_local")
    for is_z3 in (True, False):
        esat_sql = build_dbt_esat_sql(esat_sat, stg_sq, esat_ir, prof, is_z3_view=is_z3)
        env.parse(esat_sql)
        assert "{{ ref('stg_Order\\'s') }}" in esat_sql
        if not is_z3:
            assert "{{ ref('lnk_order\\'s') }}" in esat_sql

    rewritten = rewrite_dbt_vault_refs(
        'SELECT * FROM raw_vault."lnk_order\'s" AS l',
        esat_ir,
        {},
        dialect="duckdb",
    )
    env.parse(rewritten)
    assert "{{ ref('lnk_order\\'s') }}" in rewritten


def test_query_counterexamples_quotes_embedded_double_quotes_and_keywords() -> None:
    """query_counterexamples handles embedded double-quote and keyword column names."""
    conn = duckdb.connect(":memory:")
    try:
        conn.execute('CREATE TABLE ce_t ("col""quote" VARCHAR, "select" INT, "ts""col" TIMESTAMPTZ)')
        conn.execute(
            """INSERT INTO ce_t VALUES ('val"1', 42, TIMESTAMPTZ '2026-11-28 00:00:00+00')"""
        )
        rows = query_counterexamples(conn, "SELECT * FROM ce_t", set())
        assert len(rows) == 1
        assert rows[0]['col"quote'] == 'val"1'
        assert rows[0]["select"] == 42
        assert str(rows[0]['ts"col']).startswith("2026-11-28T00:00:00")
    finally:
        conn.close()

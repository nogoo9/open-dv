"""WP-1C.2 tests: 11-target federation lowering, snap_union CTE hoist, and Estate SQL packs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    CrosswalkBindingSpec,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec, LockedHubGrainSpec, LockedSatelliteSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DecimalType,
    DraftField,
    LinkParticipantSpec,
    PredicateLeaf,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LoadSemanticsSpec,
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    RefTableSpec,
    SeedRecordsSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.service.workflows._storage_helpers import (
    classify_target_artifact_kind,
    emit_and_validate_estate_tests,
    execute_estate_tests_local,
)
from opendv.storage import (
    ALL_TARGET_IDS,
    SQL_TARGET_IDS,
    DbtEmitter,
    IcebergEmitter,
    ParquetEmitter,
    SqlAstVerifier,
    SqlGlotVaultCompiler,
    TargetEvalGate,
    WaveMigrator,
)
from opendv.storage._eval_runtime import arrow_table_to_pylist_utc
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.emitters._estate_verify_sql import (
    ESTATE_SQL_PREAMBLES,
    collect_estate_pack_defects,
    emit_estate_verification_pack,
    execute_estate_pack_duckdb,
    execute_estate_pack_on_conn,
    validate_high_water_mark,
    verify_estate_pack_readonly,
)
from opendv.storage.sql_compiler._federation_compiler import (
    validate_safe_ident,
    validate_safe_schema,
)
from opendv.storage.sql_compiler._federation_dml import (
    build_crosswalk_sal_dml,
    build_duckdb_mounted_stubs_sql,
)
from opendv.storage.sql_compiler.entity_ddl import compile_entity_scoped_sql

_HINTS = PhysicalLayoutHints(cluster_by_cols=["hk_instrument"])
_ZERO = "0" * 64
_TS = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)


def _f(fid: int, name: str, ltype: Any, *, nullable: bool = False) -> IRField:
    return IRField(field_id=fid, name=name, logical_type=ltype, nullable=nullable, is_pii=False)


def _hub_cols(hk_name: str, *bks: str) -> list[IRField]:
    cols = [_f(1, hk_name, "FIXED_BINARY_32")]
    for idx, bk in enumerate(bks, start=2):
        cols.append(_f(idx, bk, "UTF8_STRING"))
    base = 2 + len(bks)
    return [
        *cols,
        _f(base, "bkcc", "UTF8_STRING"),
        _f(base + 1, "load_dts", "TIMESTAMP_UTC_US"),
        _f(base + 2, "rec_src", "UTF8_STRING"),
    ]


def _sat_cols(hk_name: str, *attrs: tuple[str, Any]) -> list[IRField]:
    return [
        _f(1, hk_name, "FIXED_BINARY_32"),
        _f(2, "load_dts", "TIMESTAMP_UTC_US"),
        _f(3, "rec_src", "UTF8_STRING"),
        _f(4, "hash_diff", "FIXED_BINARY_32"),
        *[_f(5 + idx, name, ltype, nullable=True) for idx, (name, ltype) in enumerate(attrs)],
    ]


def _sal_cols(hk_sal: str, hk_l: str, hk_r: str, *extra: tuple[str, Any]) -> list[IRField]:
    cols = [
        _f(1, hk_sal, "FIXED_BINARY_32"),
        _f(2, hk_l, "FIXED_BINARY_32"),
        _f(3, hk_r, "FIXED_BINARY_32"),
    ]
    for idx, (name, ltype) in enumerate(extra, start=4):
        cols.append(_f(idx, name, ltype, nullable=True))
    base = 4 + len(extra)
    return [*cols, _f(base, "load_dts", "TIMESTAMP_UTC_US"), _f(base + 1, "rec_src", "UTF8_STRING")]


def _hub_contract(
    hub_name: str,
    owner: str,
    *,
    schema_hint: str = "core_vault",
    bk_col: str = "isin",
    ports: list[LogicalPortContractSpec] | None = None,
) -> EnterpriseHubContractSpec:
    return EnterpriseHubContractSpec(
        hub_name=hub_name,
        concept_uri=f"https://example.org/fibo/{hub_name}",
        glossary_term=GlossaryTermSpec(
            label=hub_name,
            definition=f"Canonical {hub_name} enterprise entity.",
        ),
        contract_epoch=2,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=(bk_col,),
            key_tier="TIER_1_GLOBAL_STANDARD",
            bk_types={bk_col: "UTF8_STRING"},
        ),
        hash_recipe=HashRecipeSpec(
            target_col=f"hk_{hub_name.removeprefix('hub_')}",
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=[bk_col],
            key_columns=[bk_col],
            sort_alphabetically=False,
        ),
        exported_ports=ports or [],
        owner_project_id=owner,
        target_schema_hint=schema_hint,
        status="ACTIVE",
    )


def _producer_ir_and_locks() -> tuple[CertifiedVaultIR, EvolutionLockSpec]:
    hub_inst = CertifiedHubSpec(
        hub_name="hub_instrument",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                source_id="src",
                table_id="src:inst",
                col_name="isin",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[SourceBindingSpec(source_id="src", table_id="src:inst", col_mappings={})],
        columns=_hub_cols("hk_instrument", "isin"),
        hash_recipe=HashRecipeSpec(
            target_col="hk_instrument",
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=["isin"],
            key_columns=["isin"],
            sort_alphabetically=False,
        ),
        physical_hints=_HINTS,
    )
    sat_base = CertifiedSatelliteSpec(
        sat_name="sat_eq_instrument",
        sat_kind="STANDARD",
        parent_name="hub_instrument",
        source_id="src",
        source_table_id="src:inst",
        attributes=[
            DraftField(name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False),
            DraftField(name="lot_size", logical_type="INT32", nullable=True, is_pii=False),
        ],
        columns=_sat_cols("hk_instrument", ("ticker", "UTF8_STRING"), ("lot_size", "INT32")),
        hash_recipe=HashRecipeSpec(
            target_col="hash_diff",
            recipe_kind="SAT_HASH_DIFF",
            source_columns=["ticker", "lot_size"],
            sort_alphabetically=True,
            key_columns=["hk_instrument"],
        ),
        physical_hints=_HINTS,
    )
    sat_ext = CertifiedSatelliteSpec(
        sat_name="sat_eq_instrument_ext_v2",
        sat_kind="EXT",
        parent_name="hub_instrument",
        source_id="src",
        source_table_id="src:inst",
        extends_sat_name="sat_eq_instrument",
        companion_epoch=2,
        attributes=[
            DraftField(name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False),
            DraftField(name="lot_size", logical_type="INT64", nullable=True, is_pii=False),
            DraftField(
                name="exchange_mic", logical_type="UTF8_STRING", nullable=True, is_pii=False
            ),
        ],
        columns=_sat_cols(
            "hk_instrument",
            ("ticker", "UTF8_STRING"),
            ("lot_size", "INT64"),
            ("exchange_mic", "UTF8_STRING"),
        ),
        physical_hints=_HINTS,
    )
    port = LogicalPortContractSpec(
        port_view_name="vw_port_equities_instrument",
        upstream_project_id="equities",
        upstream_wave_number=2,
        entity_name="hub_instrument",
        parent_hk_col="hk_instrument",
        exposed_fields=[
            _f(1, "ticker", "UTF8_STRING", nullable=True),
            _f(2, "lot_size", "INT64", nullable=True),
            _f(3, "exchange_mic", "UTF8_STRING", nullable=True),
        ],
        contract_sha256="a" * 64,
    )
    bronze = BronzeTableSpec(
        table_name="bronze_inst",
        source_id="src",
        source_table_id="src:inst",
        columns=[
            _f(1, "isin", "UTF8_STRING"),
            _f(2, "ticker", "UTF8_STRING", nullable=True),
            _f(3, "lot_size", "INT32", nullable=True),
            _f(4, "exchange_mic", "UTF8_STRING", nullable=True),
        ],
    )
    stg = StagingViewSpec(
        view_name="stg_inst",
        source_id="src",
        source_table_id="src:inst",
        col_lineage_mappings={
            "isin": "isin",
            "ticker": "ticker",
            "lot_size": "lot_size",
            "exchange_mic": "exchange_mic",
        },
        hash_recipes=[
            hub_inst.hash_recipe,  # type: ignore[list-item]
            sat_base.hash_recipe,  # type: ignore[list-item]
        ],
        projected_fields=list(bronze.columns),
    )
    ir = CertifiedVaultIR(
        project_id="equities",
        ontology_version="1.0.0",
        wave_number=2,
        bronze_tables=[bronze],
        staging_views=[stg],
        hubs=[hub_inst],
        satellites=[sat_base, sat_ext],
        logical_ports=[port],
        reference_tables=[
            RefTableSpec(
                ref_name="ref_inst_map",
                enum_uri="https://example.org/ref/inst_map",
                code_col="legacy_id",
                label_col="canon_isin",
                codes={"LEG1": "US0001"},
            )
        ],
    )
    locks = EvolutionLockSpec(
        wave_number=2,
        locked_sat_specs={
            "sat_eq_instrument": LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_instrument",
                attr_types={"ticker": "UTF8_STRING", "lot_size": "INT32"},
            ),
            "sat_eq_instrument_ext_v2": LockedSatelliteSpec(
                sat_kind="EXT",
                parent_name="hub_instrument",
                extends_sat_name="sat_eq_instrument",
                companion_epoch=2,
                attr_types={
                    "ticker": "UTF8_STRING",
                    "lot_size": "INT64",
                    "exchange_mic": "UTF8_STRING",
                },
            ),
        },
    )
    return ir, locks


def _consumer_ir() -> CertifiedVaultIR:
    port = LogicalPortContractSpec(
        port_view_name="vw_port_equities_instrument",
        upstream_project_id="equities",
        upstream_wave_number=2,
        entity_name="hub_instrument",
        parent_hk_col="hk_instrument",
        exposed_fields=[
            _f(1, "ticker", "UTF8_STRING", nullable=True),
            _f(2, "lot_size", "INT64", nullable=True),
        ],
        contract_sha256="b" * 64,
    )
    inst_hc = _hub_contract(
        "hub_instrument", "equities", schema_hint="core_eq", bk_col="isin", ports=[port]
    )
    issuer_hc = _hub_contract("hub_issuer", "core_ref", schema_hint="core_ref", bk_col="lei")
    mounts = [
        MountedEntityContractSpec(
            upstream_project_id="equities",
            upstream_wave_number=2,
            entity_name="hub_instrument",
            mount_role="EXTERNAL_READ_ONLY",
            contract_epoch=2,
            contract_sha256="b" * 64,
            hub_contract=inst_hc,
            logical_ports=[port],
        ),
        MountedEntityContractSpec(
            upstream_project_id="core_ref",
            upstream_wave_number=1,
            entity_name="hub_issuer",
            mount_role="HUB_FEEDER",
            contract_epoch=2,
            contract_sha256="c" * 64,
            hub_contract=issuer_hc,
        ),
    ]
    hub_inst = CertifiedHubSpec(
        hub_name="hub_instrument",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                source_id="src",
                table_id="src:risk",
                col_name="isin",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[SourceBindingSpec(source_id="src", table_id="src:risk", col_mappings={})],
        columns=_hub_cols("hk_instrument", "isin"),
        physical_hints=_HINTS,
    )
    hub_issuer = CertifiedHubSpec(
        hub_name="hub_issuer",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                source_id="src",
                table_id="src:risk",
                col_name="lei",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[SourceBindingSpec(source_id="src", table_id="src:risk", col_mappings={})],
        columns=_hub_cols("hk_issuer", "lei"),
        hash_recipe=HashRecipeSpec(
            target_col="hk_issuer",
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=["lei"],
            key_columns=["lei"],
            sort_alphabetically=False,
        ),
        physical_hints=_HINTS,
    )
    bronze = BronzeTableSpec(
        table_name="bronze_risk",
        source_id="src",
        source_table_id="src:risk",
        columns=[_f(1, "lei", "UTF8_STRING"), _f(2, "isin", "UTF8_STRING")],
    )
    stg = StagingViewSpec(
        view_name="stg_risk",
        source_id="src",
        source_table_id="src:risk",
        col_lineage_mappings={"lei": "lei", "isin": "isin"},
        hash_recipes=[
            hub_issuer.hash_recipe,  # type: ignore[list-item]
            HashRecipeSpec(
                target_col="hk_instrument",
                recipe_kind="HUB_HK",
                bkcc_literal="GLOBAL",
                source_columns=["isin"],
                key_columns=["isin"],
                sort_alphabetically=False,
            ),
            HashRecipeSpec(
                target_col="hk_inst_issuer",
                recipe_kind="LINK_HK",
                source_columns=["isin", "lei"],
                key_columns=["isin", "lei"],
                sort_alphabetically=False,
            ),
        ],
        projected_fields=list(bronze.columns),
    )
    lnk = CertifiedLinkSpec(
        link_name="lnk_inst_issuer",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="INST",
                fk_col_name="hk_instrument",
                source_col_names=["isin"],
            ),
            LinkParticipantSpec(
                hub_name="hub_issuer",
                role_name="ISSUER",
                fk_col_name="hk_issuer",
                source_col_names=["lei"],
            ),
        ],
        source_bindings=[SourceBindingSpec(source_id="src", table_id="src:risk", col_mappings={})],
        columns=_sal_cols("hk_inst_issuer", "hk_instrument", "hk_issuer"),
        physical_hints=_HINTS,
    )
    bv_sat = BusinessRuleSatSpec(
        sat_name="bv_sat_instrument_lot",
        parent_name="hub_instrument",
        parent_hk_col="hk_instrument",
        rule_id="RULE_LOT_COPY",
        inputs=[
            BusinessSatInputSpec(alias="h", entity_name="hub_instrument", join_kind="ANCHOR"),
            BusinessSatInputSpec(
                alias="p", entity_name="vw_port_equities_instrument", join_kind="LEFT"
            ),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="port_ticker",
                logical_type="UTF8_STRING",
                nullable=True,
                expr=ColRefExpr(source_alias="p", column_name="ticker"),
            )
        ],
    )
    mart = MartViewSpec(
        view_name="vw_risk_inst",
        zone_id="Z4",
        root_entity="hub_instrument",
        joined_entities=["vw_port_equities_instrument"],
        columns=[
            _f(1, "hk_instrument", "FIXED_BINARY_32"),
            _f(2, "ticker", "UTF8_STRING", nullable=True),
        ],
        select_exprs={
            "hk_instrument": "hub_instrument.hk_instrument",
            "ticker": "vw_port_equities_instrument.ticker",
        },
    )
    return CertifiedVaultIR(
        project_id="assetrisk_bv",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[bronze],
        staging_views=[stg],
        hubs=[hub_inst, hub_issuer],
        links=[lnk],
        business_rule_sats=[bv_sat],
        information_marts=[mart],
        mounted_contracts=mounts,
    )


def _pit_k4_ir() -> CertifiedVaultIR:
    hub = CertifiedHubSpec(
        hub_name="hub_instrument",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                source_id="src",
                table_id="src:i",
                col_name="isin",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        columns=_hub_cols("hk_instrument", "isin"),
        physical_hints=_HINTS,
    )
    sats = [
        CertifiedSatelliteSpec(
            sat_name=f"sat_part_{i}",
            sat_kind="STANDARD",
            parent_name="hub_instrument",
            source_id="src",
            source_table_id="src:i",
            is_bitemporal=(i == 0),
            applied_dts_col=("applied_dts" if i == 0 else None),
            attributes=[
                DraftField(name=f"v{i}", logical_type="UTF8_STRING", nullable=True, is_pii=False)
            ],
            columns=[
                *_sat_cols("hk_instrument", (f"v{i}", "UTF8_STRING")),
                *([_f(6, "applied_dts", "TIMESTAMP_UTC_US")] if i == 0 else []),
            ],
            physical_hints=_HINTS,
        )
        for i in range(4)
    ]
    pit = PitBridgeSpec(
        object_name="pit_instrument_k4",
        object_kind="PIT",
        root_hub="hub_instrument",
        target_satellites_or_links=[s.sat_name for s in sats],
        grain_cols=["hk_instrument", "snapshot_dts"],
    )
    return CertifiedVaultIR(
        project_id="pit_test",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[hub],
        satellites=sats,
        pit_bridges=[pit],
    )


def test_producer_vw_port_coalesce_11_targets_and_duckdb_runtime(tmp_path: Path) -> None:
    ir, locks = _producer_ir_and_locks()
    verifier = SqlAstVerifier()

    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir, locks=locks)
        assert "ports/vw_port_equities_instrument.port.json" in bundle.files
        assert "00_mounted_stubs_local_only.sql" not in bundle.files
        port_doc = LogicalPortContractSpec.model_validate_json(
            bundle.files["ports/vw_port_equities_instrument.port.json"]
        )
        assert port_doc.port_view_name == "vw_port_equities_instrument"
        assert "vw_port_equities_instrument" in bundle.ddl_sql
        assert "COALESCE(" in bundle.ddl_sql
        ext_pos = bundle.ddl_sql.find("s_ext_1.lot_size")
        base_pos = bundle.ddl_sql.find("s_base_0.lot_size")
        assert 0 < ext_pos < base_pos
        diags = verifier.verify_sql(bundle.full_sql, tid, ir=ir, locks=locks)
        assert not diags, f"{tid}: {diags}"
        mig = WaveMigrator().compile_migration(ir, ir, tid, locks=locks)
        assert any("vw_port_equities_instrument" in stmt for stmt in mig)

    dbt_dir = tmp_path / "dbt"
    dbt_bundle = DbtEmitter().emit(ir, output_dir=dbt_dir)
    assert "models/Z3_business_vault/vw_port_equities_instrument.sql" in dbt_bundle.files
    assert "ports/vw_port_equities_instrument.port.json" in dbt_bundle.files
    assert "00_mounted_stubs_local_only.sql" not in dbt_bundle.files
    port_dbt_sql = dbt_bundle.files["models/Z3_business_vault/vw_port_equities_instrument.sql"]
    assert "{{ ref('sat_eq_instrument_ext_v2') }}" in port_dbt_sql
    assert "{{ ref('sat_eq_instrument') }}" in port_dbt_sql
    assert TargetEvalGate().verify_format_bundle("dbt", dbt_dir, ir) == []

    ice_bundle = IcebergEmitter().emit(ir)
    assert "ports/vw_port_equities_instrument.port.json" in ice_bundle.files
    assert not any("vw_port_" in k and k.endswith(".metadata.json") for k in ice_bundle.files)
    assert "00_mounted_stubs_local_only.sql" not in ice_bundle.files

    pq_dir = tmp_path / "parquet"
    pq_bundle = ParquetEmitter().emit(ir, pq_dir)
    assert "ports/vw_port_equities_instrument.port.json" in pq_bundle.files
    assert not any("vw_port_" in k and k.endswith(".parquet") for k in pq_bundle.files)
    assert "00_mounted_stubs_local_only.sql" not in pq_bundle.files

    # Execute vw_port_* live in :memory: DuckDB verifying COALESCE(ext, base) & zero-key exclusion.
    duck = SqlGlotVaultCompiler("duckdb_local").compile(ir, locks=locks)
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(duck.ddl_sql)
        hk1, hk2 = bytes.fromhex("11" * 32), bytes.fromhex("22" * 32)
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'US1', 'GLOBAL', ?, 'src')", [hk1, _TS]
        )
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'US2', 'GLOBAL', ?, 'src')", [hk2, _TS]
        )
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'UNKNOWN', 'GLOBAL', ?, 'SEED')",
            [bytes.fromhex(_ZERO), _TS],
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument VALUES (?, ?, 'src', ?, 'BASE1', 100)",
            [hk1, _TS, hk1],
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument VALUES (?, ?, 'src', ?, 'BASE2', 200)",
            [hk2, _TS, hk2],
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument_ext_v2 VALUES (?, ?, 'src', ?, 'EXT1', 999, 'XNYS')",
            [hk1, _TS, hk1],
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument_ext_v2 VALUES (?, ?, 'src', ?, NULL, NULL, 'XNAS')",
            [hk2, _TS, hk2],
        )
        rows = conn.execute(
            "SELECT ticker, lot_size, exchange_mic FROM business_vault.vw_port_equities_instrument ORDER BY exchange_mic DESC"
        ).fetchall()
        assert rows == [("EXT1", 999, "XNYS"), ("BASE2", 200, "XNAS")]
    finally:
        conn.close()


def test_consumer_external_ro_vs_feeder_and_local_stubs_all_11_targets(tmp_path: Path) -> None:
    ir = _consumer_ir()
    verifier = SqlAstVerifier()

    assert len(ALL_TARGET_IDS) == 11
    for tid in ALL_TARGET_IDS:
        if tid in SQL_TARGET_IDS:
            bundle = SqlGlotVaultCompiler(tid).compile(ir)
            assert bundle.manifest is not None
            assert bundle.manifest.stubbed_boundary_hub_count == 2
            assert "ports/vw_port_equities_instrument.port.json" in bundle.files
            assert "CREATE TABLE IF NOT EXISTS raw_vault.hub_instrument" not in bundle.ddl_sql
            assert "CREATE TABLE IF NOT EXISTS raw_vault.hub_issuer" not in bundle.ddl_sql
            assert "CREATE TABLE IF NOT EXISTS core_eq.hub_instrument" not in bundle.ddl_sql
            assert "CREATE TABLE IF NOT EXISTS core_ref.hub_issuer" not in bundle.ddl_sql
            assert "CREATE TABLE hub_instrument" not in bundle.ddl_sql
            assert "CREATE TABLE hub_issuer" not in bundle.ddl_sql
            # EXTERNAL_READ_ONLY emits zero Hub DML; HUB_FEEDER emits standalone feeder SQL.
            assert not any("hub_instrument__feeder_" in k for k in bundle.files)
            assert "dml/hub_issuer__feeder_assetrisk_bv.sql" in bundle.files
            assert "core_ref.hub_issuer" in bundle.files["dml/hub_issuer__feeder_assetrisk_bv.sql"]
            assert "SYSTEM_SEED" not in bundle.files["dml/hub_issuer__feeder_assetrisk_bv.sql"]
            assert "core_eq.vw_port_equities_instrument" in bundle.ddl_sql
            diags = verifier.verify_sql(bundle.full_sql, tid, ir=ir)
            assert not diags, f"{tid}: {diags}"
            if tid == "duckdb_local":
                assert "00_mounted_stubs_local_only.sql" in bundle.files
                conn = duckdb.connect(":memory:")
                try:
                    conn.execute(bundle.files["00_mounted_stubs_local_only.sql"])
                    conn.execute(bundle.ddl_sql)
                    conn.execute(bundle.dml_sql)
                finally:
                    conn.close()
            else:
                assert "00_mounted_stubs_local_only.sql" not in bundle.files
        elif tid == "dbt":
            out = tmp_path / "dbt_cons"
            b = DbtEmitter().emit(ir, output_dir=out)
            assert "00_mounted_stubs_local_only.sql" not in b.files
            assert "models/Z2_raw_vault/hub_instrument.sql" not in b.files
            assert "models/Z2_raw_vault/hub_issuer.sql" not in b.files
            assert "models/Z2_raw_vault/hub_issuer__feeder_assetrisk_bv.sql" in b.files
            assert "models/mounted_upstream/schema.yml" in b.files
            assert "ports/vw_port_equities_instrument.port.json" in b.files
            mu = yaml.safe_load(
                (out / "models/mounted_upstream/schema.yml").read_text(encoding="utf-8")
            )
            by_src = {
                s["name"]: (s["schema"], {t["name"] for t in s["tables"]}) for s in mu["sources"]
            }
            for s in mu["sources"]:
                assert "schema" in s
                assert all("schema" not in t for t in s["tables"])
            assert by_src == {
                "mounted_upstream_core_eq": (
                    "core_eq",
                    {"hub_instrument", "vw_port_equities_instrument"},
                ),
                "mounted_upstream_core_ref": ("core_ref", {"hub_issuer"}),
            }
            bv_sql = b.files["models/Z3_business_vault/bv_sat_instrument_lot.sql"]
            assert "{{ source('mounted_upstream_core_eq', 'hub_instrument') }}" in bv_sql
            assert (
                "{{ source('mounted_upstream_core_eq', 'vw_port_equities_instrument') }}" in bv_sql
            )
            z4_sql = b.files["models/Z4_information_mart/vw_risk_inst.sql"]
            assert "{{ source('mounted_upstream_core_eq', 'hub_instrument') }}" in z4_sql
            assert (
                "{{ source('mounted_upstream_core_eq', 'vw_port_equities_instrument') }}" in z4_sql
            )
            assert "core_eq." not in z4_sql
            feeder_dbt = b.files["models/Z2_raw_vault/hub_issuer__feeder_assetrisk_bv.sql"]
            assert "{{ source('mounted_upstream_core_ref', 'hub_issuer') }}" in feeder_dbt
            assert "{% if is_incremental() %}" in feeder_dbt
            assert "{{ this }}" in feeder_dbt
            assert TargetEvalGate().verify_format_bundle("dbt", out, ir) == []
        elif tid == "iceberg":
            ib = IcebergEmitter().emit(ir)
            assert "00_mounted_stubs_local_only.sql" not in ib.files
            assert "ports/vw_port_equities_instrument.port.json" in ib.files
            assert not any("hub_instrument" in k or "hub_issuer" in k for k in ib.files)
            assert ib.manifest.stubbed_boundary_hub_count == 2
        else:
            pq_dir = tmp_path / "pq_cons"
            pb = ParquetEmitter().emit(ir, pq_dir)
            assert "00_mounted_stubs_local_only.sql" not in pb.files
            assert "ports/vw_port_equities_instrument.port.json" in pb.files
            assert not any("hub_instrument" in k or "hub_issuer" in k for k in pb.files)
            assert pb.manifest.stubbed_boundary_hub_count == 2

    # core_schema_override routes both feeder target and port reference.
    ov = SqlGlotVaultCompiler("postgres").compile(ir, core_schema_override="ent_core")
    assert "ent_core.hub_issuer" in ov.files["dml/hub_issuer__feeder_assetrisk_bv.sql"]
    assert "ent_core.vw_port_equities_instrument" in ov.ddl_sql

    # entity_ddl respects EXTERNAL_READ_ONLY, HUB_FEEDER, and upstream Logical Port.
    ro_sql = compile_entity_scoped_sql(ir, "hub_instrument")
    assert "EXTERNAL_READ_ONLY" in ro_sql.scoped_ddl and ro_sql.scoped_dml == ""
    fd_sql = compile_entity_scoped_sql(ir, "hub_issuer")
    assert "HUB_FEEDER" in fd_sql.scoped_ddl and "core_ref.hub_issuer" in fd_sql.scoped_dml
    pt_sql = compile_entity_scoped_sql(ir, "vw_port_equities_instrument")
    assert "MOUNTED LOGICAL PORT" in pt_sql.scoped_ddl

    # Fail closed on unsafe schema/ident strings.
    with pytest.raises(OpenDVError) as exc_info:
        validate_safe_schema("core; DROP TABLE x")
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    with pytest.raises(OpenDVError):
        validate_safe_ident("bad-ident;x")


def test_crosswalk_sal_dml_lowering_and_ast_safety() -> None:
    ir, _ = _producer_ir_and_locks()
    verifier = SqlAstVerifier()
    cw_ref = EnterpriseCrosswalkContractSpec(
        sal_name="sal_instrument_map",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="vw_port_equities_instrument",
                left_key_cols=["ticker"],
                right_key_cols=["canon_isin"],
                lookup_ref_table="ref_inst_map",
            )
        ],
    )
    cw_hk = EnterpriseCrosswalkContractSpec(
        sal_name="sal_instrument_hk",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="vw_port_equities_instrument",
                left_key_cols=["hk_instrument"],
                right_key_cols=["hk_instrument"],
            )
        ],
    )
    cw_sup = cw_ref.model_copy(update={"status": "SUPERSEDED"})
    assert build_crosswalk_sal_dml(cw_sup, ir, get_dialect_profile("duckdb_local"), {}) == []

    for tid in SQL_TARGET_IDS:
        prof = get_dialect_profile(tid)
        s_ref = build_crosswalk_sal_dml(cw_ref, ir, prof, {})
        s_hk = build_crosswalk_sal_dml(cw_hk, ir, prof, {})
        assert len(s_ref) == 1 and "bronze.ref_inst_map" in s_ref[0]
        assert len(s_hk) == 1 and "sal_instrument_hk" in s_hk[0]
        assert not verifier.verify_sql(";\n".join([*s_ref, *s_hk]), tid, ir=ir)

    # Non-ref bronze table bypass into sal_* MUST remain blocked by SqlAstVerifier.
    bypass = verifier.verify_sql(
        "INSERT INTO raw_vault.sal_illegal (hk_sal) SELECT hk_a FROM bronze.bronze_inst",
        "duckdb_local",
        ir=ir,
    )
    assert any(d.rule_id == "EVAL-AST-01" for d in bypass)

    # Entity-scoped crosswalk compilation and raw BK binding.
    cw_raw = EnterpriseCrosswalkContractSpec(
        sal_name="sal_raw_bk",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="vw_port_equities_instrument",
                left_key_cols=["ticker"],
                right_key_cols=["exchange_mic"],
            )
        ],
    )
    es = compile_entity_scoped_sql(ir, "sal_raw_bk", crosswalk_contracts=[cw_raw])
    assert "sal_raw_bk" in es.scoped_dml
    assert not verifier.verify_sql(es.scoped_dml, "duckdb_local", ir=ir)


def test_pit_snap_union_hoisted_to_single_cte_and_duckdb_equivalence() -> None:
    ir = _pit_k4_ir()
    verifier = SqlAstVerifier()

    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(ir)
        assert bundle.dml_sql.count("WITH snap_pts AS (") == 1
        pit_insert = next(
            s for s in bundle.dml_statements if "pit_instrument_k4" in s and "snap_pts" in s
        )
        # Hub appears once inside the hoisted CTE (O(K) instead of O(K^2)).
        assert pit_insert.count("FROM raw_vault.hub_instrument") == 1
        if tid == "sqlserver_fabric":
            assert pit_insert.index("WITH snap_pts AS (") < pit_insert.index("INSERT INTO")
        else:
            assert pit_insert.index("INSERT INTO") < pit_insert.index("WITH snap_pts AS (")
        diags = verifier.verify_sql(bundle.full_sql, tid, ir=ir)
        assert not diags, f"{tid}: {diags}"

    # Verify live point-in-time resolution on :memory: DuckDB including bitemporal sat_part_0.
    duck = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(duck.ddl_sql)
        hk = bytes.fromhex("33" * 32)
        t1 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        t2 = datetime(2026, 1, 2, 0, 0, 0, tzinfo=UTC)
        t3 = datetime(2026, 1, 3, 0, 0, 0, tzinfo=UTC)
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'ISIN3', 'GLOBAL', ?, 'src')", [hk, t1]
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_part_0 VALUES (?, ?, 'src', ?, 'A1', ?)", [hk, t2, hk, t2]
        )
        conn.execute("INSERT INTO raw_vault.sat_part_1 VALUES (?, ?, 'src', ?, 'B1')", [hk, t3, hk])
        conn.execute(duck.dml_sql)
        rows = arrow_table_to_pylist_utc(
            conn.sql(
                "SELECT snapshot_dts, sat_part_0_load_dts, sat_part_1_load_dts "
                "FROM business_vault.pit_instrument_k4 ORDER BY snapshot_dts"
            ).to_arrow_table()
        )
        assert len(rows) == 3
        assert (
            rows[0]["sat_part_0_load_dts"].year == 1900
            and rows[0]["sat_part_1_load_dts"].year == 1900
        )
        assert (
            rows[1]["sat_part_0_load_dts"].day == 2 and rows[1]["sat_part_1_load_dts"].year == 1900
        )
        assert rows[2]["sat_part_0_load_dts"].day == 2 and rows[2]["sat_part_1_load_dts"].day == 3
    finally:
        conn.close()


def test_estate_verify_pack_all_targets_and_duckdb_fault_detection(tmp_path: Path) -> None:
    ir, locks = _producer_ir_and_locks()
    ir = ir.model_copy(
        update={
            "links": [
                CertifiedLinkSpec(
                    link_name="sal_inst",
                    link_kind="SAME_AS",
                    participants=[
                        LinkParticipantSpec(
                            hub_name="hub_instrument",
                            role_name="LEFT",
                            fk_col_name="hk_inst_l",
                            source_col_names=["isin"],
                        ),
                        LinkParticipantSpec(
                            hub_name="hub_instrument",
                            role_name="RIGHT",
                            fk_col_name="hk_inst_r",
                            source_col_names=["isin"],
                        ),
                    ],
                    columns=_sal_cols("hk_sal_inst", "hk_inst_l", "hk_inst_r"),
                    physical_hints=_HINTS,
                )
            ]
        }
    )

    for tid in SQL_TARGET_IDS:
        out_dir = tmp_path / tid
        pack = emit_estate_verification_pack(ir, tid, locks=locks, output_dir=out_dir)
        assert pack.preamble_sql == ESTATE_SQL_PREAMBLES[tid]
        if pack.preamble_sql:
            assert pack.sql.startswith(pack.preamble_sql)
        if tid == "clickhouse":
            assert "SETTINGS max_execution_time = 300" in pack.sql
        assert (out_dir / "verification/estate_verification_pack.sql").is_file()
        assert verify_estate_pack_readonly(pack.sql, tid) is None
        assert TargetEvalGate().verify_estate_sql_pack(pack.sql, tid) == []

    # dbt emits both SQL pack and estate_schema_tests.yml with relationships tests.
    dbt_dir = tmp_path / "dbt_est"
    dbt_pack = emit_estate_verification_pack(ir, "dbt", output_dir=dbt_dir)
    assert (dbt_dir / "verification/estate_schema_tests.yml").is_file()
    yml = yaml.safe_load(dbt_pack.dbt_tests_yaml)
    assert yml["version"] == 2 and any(m["name"] == "sal_inst" for m in yml["models"])

    # Consumer mounted Hub relationships use schema-matched source('<name>', ...).
    cons_pack = emit_estate_verification_pack(_consumer_ir(), "dbt")
    assert "source('mounted_upstream_core_eq', 'hub_instrument')" in cons_pack.dbt_tests_yaml
    assert "source('mounted_upstream_core_ref', 'hub_issuer')" in cons_pack.dbt_tests_yaml

    # Compiler + DbtEmitter integration with include_estate_tests=True.
    comp = SqlGlotVaultCompiler("duckdb_local").compile(ir, locks=locks, include_estate_tests=True)
    assert "verification/estate_verification_pack.sql" in comp.files
    assert comp.manifest is not None and comp.manifest.estate_sql_pack_sha256 is not None
    dbt_b = DbtEmitter().emit(ir, include_estate_tests=True)
    assert "verification/estate_schema_tests.yml" in dbt_b.files
    assert dbt_b.manifest.estate_sql_pack_sha256 is not None

    # Live DuckDB clean pass + injected defect detection (dup, collision, orphan, self-link, sat orphan).
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(comp.ddl_sql)
        hk1 = bytes.fromhex("aaaaaaaa" + "11" * 28)
        hk2 = bytes.fromhex("aaaaaaaa" + "22" * 28)
        hk_orphan = bytes.fromhex("bbbbbbbb" + "33" * 28)
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'US1', 'GLOBAL', ?, 'src')", [hk1, _TS]
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument VALUES (?, ?, 'src', ?, 'T1', 1)",
            [hk1, _TS, hk1],
        )
        assert collect_estate_pack_defects(conn, ir) == []

        # Inject prefix collision (hk2 shares 8-hex prefix 'aaaaaaaa'), orphan FK, self-link, orphan sat.
        conn.execute(
            "INSERT INTO raw_vault.hub_instrument VALUES (?, 'US2', 'GLOBAL', ?, 'src')", [hk2, _TS]
        )
        conn.execute(
            "INSERT INTO raw_vault.sal_inst VALUES (?, ?, ?, ?, 'src')",
            [hk_orphan, hk_orphan, hk_orphan, _TS],
        )
        conn.execute(
            "INSERT INTO raw_vault.sat_eq_instrument VALUES (?, ?, 'src', ?, 'T9', 9)",
            [hk_orphan, _TS, hk_orphan],
        )
        defects = collect_estate_pack_defects(conn, ir)
        assert any("hub_instrument" in d for d in defects)
        assert any("sal_inst" in d for d in defects)
        assert any("sat_eq_instrument" in d for d in defects)
    finally:
        conn.close()

    # File-backed execute_estate_pack_duckdb & _storage_helpers wiring.
    db_file = tmp_path / "vault.duckdb"
    fconn = duckdb.connect(str(db_file))
    try:
        fconn.execute(comp.ddl_sql)
    finally:
        fconn.close()
    res = execute_estate_pack_duckdb(
        db_file, comp.files["verification/estate_verification_pack.sql"]
    )
    assert len(res) > 0
    with duckdb.connect(":memory:") as empty_conn:
        assert execute_estate_pack_on_conn(empty_conn, "  ") == []
    assert (
        execute_estate_tests_local(
            db_file,
            comp.files["verification/estate_verification_pack.sql"],
            execute_estate_tests=False,
        )
        == []
    )
    assert (
        len(
            execute_estate_tests_local(
                db_file,
                comp.files["verification/estate_verification_pack.sql"],
                execute_estate_tests=True,
            )
        )
        > 0
    )
    assert classify_target_artifact_kind("duckdb_local", "ports/vw_port_x.port.json") == "metadata"
    assert classify_target_artifact_kind("duckdb_local", "00_mounted_stubs_local_only.sql") == "ddl"
    sha_none, paths_none = emit_and_validate_estate_tests(
        ir, "duckdb_local", tmp_path / "h0", include_estate_tests=False
    )
    assert sha_none is None and paths_none == []
    sha_ok, paths_ok = emit_and_validate_estate_tests(
        ir, "dbt", tmp_path / "h1", include_estate_tests=True
    )
    assert sha_ok is not None and "verification/estate_schema_tests.yml" in paths_ok

    # Input validation & missing DB fail-closed.
    with pytest.raises(OpenDVError):
        validate_high_water_mark("2026-01-01'; DROP TABLE x; --")
    with pytest.raises(OpenDVError):
        validate_high_water_mark("2026-02-30T00:00:00Z")
    with pytest.raises(OpenDVError):
        emit_estate_verification_pack(ir, "duckdb_local", prefix_len=0)
    with pytest.raises(OpenDVError) as miss_exc:
        execute_estate_pack_duckdb(tmp_path / "missing.duckdb", "SELECT 1")
    assert miss_exc.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    with pytest.raises(OpenDVError) as bad_exc:
        execute_estate_tests_local(
            tmp_path / "missing.duckdb", "DROP TABLE x", execute_estate_tests=True
        )
    assert bad_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # TargetEvalGate.verify_duckdb_runtime integration with include_estate_tests=True.
    run_ir, run_locks = _producer_ir_and_locks()
    duck_b = SqlGlotVaultCompiler("duckdb_local").compile(run_ir, locks=run_locks)
    assert (
        TargetEvalGate().verify_duckdb_runtime(
            run_ir,
            duck_b.ddl_sql,
            duck_b.dml_sql,
            physical_aliases=duck_b.physical_aliases,
            include_estate_tests=True,
        )
        == []
    )
    # verify_estate_sql_pack failure branches.
    assert (
        verify_estate_pack_readonly("DROP TABLE raw_vault.hub_instrument", "duckdb_local")
        is not None
    )
    assert TargetEvalGate().verify_estate_sql_pack(
        "DROP TABLE x", "duckdb_local", raise_on_error=False
    )
    with pytest.raises(OpenDVError) as gate_exc:
        TargetEvalGate().verify_estate_sql_pack("DROP TABLE x", "duckdb_local", raise_on_error=True)
    assert gate_exc.value.error_code == ErrorCode.EMITTER_VERIFICATION_FAILED


def test_consumer_verify_duckdb_runtime_and_estate_override() -> None:
    ir = _consumer_ir()
    gate = TargetEvalGate()
    for ov in (None, "ent_core"):
        duck_c = SqlGlotVaultCompiler("duckdb_local").compile(ir, core_schema_override=ov)
        stubs_and_ddl = duck_c.files["00_mounted_stubs_local_only.sql"] + "\n" + duck_c.ddl_sql
        assert (
            gate.verify_duckdb_runtime(
                ir,
                stubs_and_ddl,
                duck_c.dml_sql,
                physical_aliases=duck_c.physical_aliases,
                include_estate_tests=True,
                core_schema_override=ov,
            )
            == []
        )
        # EVAL-RUN-03 must check HUB_FEEDER hubs (core_ref/ent_core), not silently skip them.
        tgt_sch = ov or "core_ref"
        bad_dml = duck_c.dml_sql + (
            f"\nINSERT INTO {tgt_sch}.hub_issuer "
            f"VALUES (UNHEX(SHA256(CAST((SELECT COUNT(*) FROM {tgt_sch}.hub_issuer) AS VARCHAR))), "
            "'LEI9', 'GLOBAL', CAST('2026-01-01T00:00:00Z' AS TIMESTAMPTZ), 'dup');"
        )
        errs = gate.verify_duckdb_runtime(
            ir,
            stubs_and_ddl,
            bad_dml,
            physical_aliases=duck_c.physical_aliases,
            core_schema_override=ov,
            raise_on_error=False,
        )
        assert any("EVAL-RUN-03" in e and "hub_issuer" in e for e in errs)


def test_dbt_z4_override_multi_feeder_unbound_and_crosswalk_selects(tmp_path: Path) -> None:
    ir = _consumer_ir()
    # Single-schema core_schema_override collapses mounted_upstream to one valid source entry.
    out_ov = tmp_path / "dbt_ov"
    b_ov = DbtEmitter().emit(ir, core_schema_override="ent_core", output_dir=out_ov)
    mu_ov = yaml.safe_load(
        (out_ov / "models/mounted_upstream/schema.yml").read_text(encoding="utf-8")
    )
    assert len(mu_ov["sources"]) == 1
    assert mu_ov["sources"][0]["name"] == "mounted_upstream"
    assert mu_ov["sources"][0]["schema"] == "ent_core"
    assert all("schema" not in t for t in mu_ov["sources"][0]["tables"])
    z4_ov = b_ov.files["models/Z4_information_mart/vw_risk_inst.sql"]
    assert "{{ source('mounted_upstream', 'hub_instrument') }}" in z4_ov
    assert "{{ source('mounted_upstream', 'vw_port_equities_instrument') }}" in z4_ov
    assert "ent_core." not in z4_ov
    assert TargetEvalGate().verify_format_bundle("dbt", out_ov, ir) == []

    # Multi-binding HUB_FEEDER uses UNION ALL, col_mappings, filter_ast, and is_incremental().
    b2 = BronzeTableSpec(
        table_name="bronze_risk_alt",
        source_id="src",
        source_table_id="src:risk_alt",
        columns=[_f(1, "lei_alt", "UTF8_STRING"), _f(2, "active", "UTF8_STRING")],
    )
    s2 = StagingViewSpec(
        view_name="stg_risk_alt",
        source_id="src",
        source_table_id="src:risk_alt",
        col_lineage_mappings={"lei_alt": "lei_alt", "active": "active"},
        projected_fields=list(b2.columns),
    )
    hub_issuer = ir.hubs[1].model_copy(
        update={
            "source_bindings": [
                *ir.hubs[1].source_bindings,
                SourceBindingSpec(
                    source_id="src",
                    table_id="src:risk_alt",
                    col_mappings={"lei": "lei_alt"},
                    load_semantics=LoadSemanticsSpec(
                        source_table_id="src:risk_alt",
                        filter_ast=PredicateLeaf(column="active", op="EQ", literal="Y"),
                    ),
                ),
            ]
        }
    )
    ir_multi = ir.model_copy(
        update={
            "bronze_tables": [*ir.bronze_tables, b2],
            "staging_views": [*ir.staging_views, s2],
            "hubs": [ir.hubs[0], hub_issuer],
        }
    )
    b_multi = DbtEmitter().emit(ir_multi)
    f_sql = b_multi.files["models/Z2_raw_vault/hub_issuer__feeder_assetrisk_bv.sql"]
    assert "UNION ALL" in f_sql
    assert "{{ ref('stg_risk') }}" in f_sql and "{{ ref('stg_risk_alt') }}" in f_sql
    assert "lei_alt" in f_sql and "active" in f_sql and "{% if is_incremental() %}" in f_sql

    # Unbound HUB_FEEDER must be skipped cleanly, never falling back to an unrelated staging view.
    hub_unbound = hub_issuer.model_copy(update={"source_bindings": []})
    b_unb = DbtEmitter().emit(ir.model_copy(update={"hubs": [ir.hubs[0], hub_unbound]}))
    assert "models/Z2_raw_vault/hub_issuer__feeder_assetrisk_bv.sql" not in b_unb.files

    # SELECT-only incremental dbt crosswalks rewrite bronze.ref_*/staging.stg_* & skip ir.links.
    prod_ir, _ = _producer_ir_and_locks()
    existing_sal = CertifiedLinkSpec(
        link_name="sal_existing",
        link_kind="SAME_AS",
        zone_id="Z3",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument", role_name="L", fk_col_name="hk_l", source_col_names=["isin"]
            ),
            LinkParticipantSpec(
                hub_name="hub_instrument", role_name="R", fk_col_name="hk_r", source_col_names=["isin"]
            ),
        ],
        columns=_sal_cols("hk_sal", "hk_l", "hk_r"),
        physical_hints=_HINTS,
    )
    prod_ir = prod_ir.model_copy(update={"links": [existing_sal]})
    cw_new = EnterpriseCrosswalkContractSpec(
        sal_name="sal_dbt_cw",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="stg_inst",
                left_key_cols=["isin"],
                right_key_cols=["canon_isin"],
                lookup_ref_table="ref_inst_map",
            )
        ],
    )
    cw_dup = cw_new.model_copy(update={"sal_name": "sal_existing"})
    out_cw = tmp_path / "dbt_cw"
    b_cw = DbtEmitter().emit(prod_ir, crosswalk_contracts=[cw_new, cw_dup], output_dir=out_cw)
    cw_sql = b_cw.files["models/Z3_business_vault/sal_dbt_cw.sql"]
    assert "INSERT " not in cw_sql.upper() and "MERGE " not in cw_sql.upper()
    assert "materialized='incremental'" in cw_sql and "{% if is_incremental() %}" in cw_sql
    assert "{{ ref('stg_inst') }}" in cw_sql
    assert "{{ source('bronze', 'ref_inst_map') }}" in cw_sql
    assert "bronze.ref_inst_map" not in cw_sql and "staging.stg_inst" not in cw_sql
    z0_yml = yaml.safe_load((out_cw / "models/Z0_bronze/schema.yml").read_text(encoding="utf-8"))
    assert "ref_inst_map" in {t["name"] for t in z0_yml["sources"][0]["tables"]}
    z3_yml = yaml.safe_load(
        (out_cw / "models/Z3_business_vault/schema.yml").read_text(encoding="utf-8")
    )
    z3_names = [m["name"] for m in z3_yml["models"]]
    assert "sal_dbt_cw" in z3_names
    assert z3_names.count("sal_existing") == 1
    assert "automate_dv.link(" in b_cw.files["models/Z3_business_vault/sal_existing.sql"]
    assert TargetEvalGate().verify_format_bundle("dbt", out_cw, prod_ir) == []


def test_crosswalk_composite_bkcc_col_bigquery_and_validation() -> None:
    ir, _ = _producer_ir_and_locks()
    cw_comp = EnterpriseCrosswalkContractSpec(
        sal_name="sal_comp_map",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="vw_port_equities_instrument",
                left_key_cols=["hk_instrument", "ticker"],
                right_key_cols=["canon_isin", "legacy_id"],
                lookup_ref_table="ref_inst_map",
            )
        ],
    )
    bq_sql = build_crosswalk_sal_dml(cw_comp, ir, get_dialect_profile("bigquery"), {})
    assert len(bq_sql) == 1
    assert "_cw_l_0" in bq_sql[0] and "_cw_l_1" in bq_sql[0]
    assert "_cw_r_0" in bq_sql[0] and "_cw_r_1" in bq_sql[0]
    assert not SqlAstVerifier().verify_sql(";\n".join(bq_sql), "bigquery", ir=ir)

    # Link with extra column verifies BigQuery lowers fallback NULL type to STRING, not VARCHAR.
    extra_sal = CertifiedLinkSpec(
        link_name="sal_comp_map",
        link_kind="SAME_AS",
        zone_id="Z3",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument", role_name="L", fk_col_name="hk_l", source_col_names=["isin"]
            ),
            LinkParticipantSpec(
                hub_name="hub_instrument", role_name="R", fk_col_name="hk_r", source_col_names=["isin"]
            ),
        ],
        columns=_sal_cols("hk_sal", "hk_l", "hk_r", ("note", "UTF8_STRING")),
        physical_hints=_HINTS,
    )
    ir_extra = ir.model_copy(update={"links": [extra_sal]})
    bq_extra = build_crosswalk_sal_dml(cw_comp, ir_extra, get_dialect_profile("bigquery"), {})
    assert "CAST(NULL AS STRING)" in bq_extra[0]
    assert "CAST(NULL AS VARCHAR)" not in bq_extra[0]
    assert not SqlAstVerifier().verify_sql(";\n".join(bq_extra), "bigquery", ir=ir_extra)

    # TIER_3_LOCAL_SCOPED mounted contract with bkcc_literal=None and bkcc_col must compile cleanly.
    t3_mc = MountedEntityContractSpec(
        upstream_project_id="ext_src",
        upstream_wave_number=1,
        entity_name="hub_local",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="d" * 64,
        hub_contract=EnterpriseHubContractSpec(
            hub_name="hub_local",
            concept_uri="https://example.org/fibo/local",
            glossary_term=GlossaryTermSpec(label="local", definition="Local scoped entity."),
            contract_epoch=1,
            grain_lock=LockedHubGrainSpec(
                canonical_bk_tuple=("ticker",),
                key_tier="TIER_3_LOCAL_SCOPED",
                bk_types={"ticker": "UTF8_STRING"},
            ),
            hash_recipe=HashRecipeSpec(
                target_col="hk_local",
                recipe_kind="HUB_HK",
                bkcc_literal=None,
                bkcc_col="src_sys",
                source_columns=["ticker"],
                key_columns=["ticker"],
                sort_alphabetically=False,
            ),
            owner_project_id="ext_src",
            target_schema_hint="ext_core",
            status="ACTIVE",
        ),
    )
    cw_t3 = EnterpriseCrosswalkContractSpec(
        sal_name="sal_t3",
        left_hub="hub_local",
        right_hub="hub_local",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="vw_port_equities_instrument",
                left_key_cols=["ticker"],
                right_key_cols=["exchange_mic"],
            )
        ],
    )
    t3_dml = build_crosswalk_sal_dml(
        cw_t3, ir.model_copy(update={"mounted_contracts": [t3_mc]}),
        get_dialect_profile("duckdb_local"), {},
    )
    assert len(t3_dml) == 1 and "src_sys" in t3_dml[0]

    # Empty key lists and unsafe lookup ref code_col fail closed.
    cw_empty = cw_comp.model_copy(
        update={
            "crosswalk_bindings": [
                CrosswalkBindingSpec(source_entity="stg_inst", left_key_cols=[], right_key_cols=["x"])
            ]
        }
    )
    with pytest.raises(OpenDVError) as exc_e:
        build_crosswalk_sal_dml(cw_empty, ir, get_dialect_profile("duckdb_local"), {})
    assert exc_e.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    bad_ref_ir = ir.model_copy(
        update={
            "reference_tables": [
                ir.reference_tables[0].model_copy(update={"code_col": "bad; DROP TABLE x"})
            ]
        }
    )
    with pytest.raises(OpenDVError) as exc_r:
        build_crosswalk_sal_dml(cw_comp, bad_ref_ir, get_dialect_profile("duckdb_local"), {})
    assert exc_r.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_duckdb_mounted_stubs_nonnull_types_and_quote_escaping() -> None:
    mc = MountedEntityContractSpec(
        upstream_project_id="ref_proj",
        upstream_wave_number=1,
        entity_name="hub_typed",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="e" * 64,
        hub_contract=EnterpriseHubContractSpec(
            hub_name="hub_typed",
            concept_uri="https://example.org/fibo/typed",
            glossary_term=GlossaryTermSpec(label="typed", definition="Typed BK hub."),
            contract_epoch=1,
            grain_lock=LockedHubGrainSpec(
                canonical_bk_tuple=("d_bk", "b_bk", "dec_bk", "bin_bk", "ts_bk", "s_bk"),
                key_tier="TIER_1_GLOBAL_STANDARD",
                bk_types={
                    "d_bk": "DATE32",
                    "b_bk": "BOOLEAN",
                    "dec_bk": DecimalType(precision=10, scale=2),
                    "bin_bk": "FIXED_BINARY_32",
                    "ts_bk": "TIMESTAMP_UTC_US",
                    "s_bk": "UTF8_STRING",
                },
            ),
            hash_recipe=HashRecipeSpec(
                target_col="hk_typed_custom",
                recipe_kind="HUB_HK",
                bkcc_literal="GLOBAL",
                source_columns=["d_bk", "b_bk", "dec_bk", "bin_bk", "ts_bk", "s_bk"],
                key_columns=["d_bk", "b_bk", "dec_bk", "bin_bk", "ts_bk", "s_bk"],
                sort_alphabetically=False,
            ),
            owner_project_id="ref_proj",
            target_schema_hint="typed_core",
            status="ACTIVE",
        ),
    )
    ir = CertifiedVaultIR(
        project_id="cons",
        ontology_version="1.0.0",
        wave_number=1,
        mounted_contracts=[mc],
        seed_records=SeedRecordsSpec(default_string="UNK'VAL", ghost_rec_src="SYS'SEED"),
    )
    stubs_sql = build_duckdb_mounted_stubs_sql(ir, get_dialect_profile("duckdb_local"), {})
    assert "SYS''SEED" in stubs_sql and "UNK''VAL" in stubs_sql
    with duckdb.connect(":memory:") as conn:
        conn.execute(stubs_sql)
        cnt = conn.execute("SELECT COUNT(*) FROM typed_core.hub_typed").fetchone()
        assert cnt is not None and cnt[0] == 2


def test_estate_pack_ast_split_dialect_guard_contract_hk_and_entity_pit_override() -> None:
    with duckdb.connect(":memory:") as conn:
        res = execute_estate_pack_on_conn(conn, "SELECT ';' AS sep; SELECT 42 AS n")
        assert [r["rows"] for r in res] == [[[";"]], [[42]]]
        with pytest.raises(OpenDVError) as exc_pg:
            execute_estate_pack_on_conn(
                conn, "SET statement_timeout = '300s'; SELECT 1", dialect="postgres"
            )
        assert exc_pg.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # Non-owner Hub HK resolves mc.hub_contract.hash_recipe.target_col in both SQL and YAML.
    ir = _consumer_ir()
    inst_mc = ir.mounted_contracts[0]
    assert inst_mc.hub_contract is not None
    custom_hc = inst_mc.hub_contract.model_copy(
        update={
            "hash_recipe": inst_mc.hub_contract.hash_recipe.model_copy(
                update={"target_col": "hk_inst_custom"}
            )
        }
    )
    ir_custom = ir.model_copy(
        update={
            "mounted_contracts": [
                inst_mc.model_copy(update={"hub_contract": custom_hc}),
                ir.mounted_contracts[1],
            ]
        }
    )
    pack = emit_estate_verification_pack(ir_custom, "dbt")
    assert "field: hk_inst_custom" in pack.dbt_tests_yaml
    assert "h.hk_inst_custom = l.hk_instrument" in pack.sql

    # entity_ddl forwards core_schema_override into build_pit_bridge_dml.
    pit_ir = ir.model_copy(
        update={
            "satellites": [
                CertifiedSatelliteSpec(
                    sat_name="sat_risk_attr",
                    sat_kind="STANDARD",
                    parent_name="hub_instrument",
                    source_id="src",
                    source_table_id="src:risk",
                    attributes=[
                        DraftField(name="v", logical_type="UTF8_STRING", nullable=True, is_pii=False)
                    ],
                    columns=_sat_cols("hk_instrument", ("v", "UTF8_STRING")),
                    physical_hints=_HINTS,
                )
            ],
            "pit_bridges": [
                PitBridgeSpec(
                    object_name="pit_inst",
                    object_kind="PIT",
                    root_hub="hub_instrument",
                    target_satellites_or_links=["sat_risk_attr"],
                    grain_cols=["hk_instrument", "snapshot_dts"],
                )
            ],
        }
    )
    es = compile_entity_scoped_sql(pit_ir, "pit_inst", core_schema_override="ent_core")
    assert "ent_core.hub_instrument" in es.scoped_dml

    from opendv.models.conformance import WitnessVectorSpec

    assert WitnessVectorSpec(inputs={"id": "EQ1"}, expected_hk_hex="0" * 64).inputs == {"id": "EQ1"}
    for bad in (
        {"inputs": {"id": "[REDACTED_EMAIL]"}, "expected_hk_hex": "0" * 64},
        {"inputs": {"id": "<MASKED_PII>"}, "expected_hk_hex": "0" * 64},
        {
            "inputs": {"hk_bypass": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"},
            "expected_hk_hex": "0" * 64,
        },
        {"inputs": {"id": "123-45-6789"}, "expected_hk_hex": "0" * 64},
        {"inputs": {"id": "EQ1"}, "bkcc_literal": "[REDACTED_EMAIL]", "expected_hk_hex": "0" * 64},
        {"inputs": {"id": "EQ1"}, "expected_hk_hex": "[REDACTED_EMAIL]"},
    ):
        with pytest.raises(OpenDVError):
            WitnessVectorSpec(**bad)  # type: ignore[arg-type]


def test_multidomain_shared_hub_port_schemas_and_rank() -> None:
    """Two domains exporting ports on a shared hub_name keep distinct upstream port schemas."""
    from opendv.storage.emitters.dbt import DbtEmitter
    from opendv.storage.sql_compiler._federation_compiler import resolve_federation_context

    def _mk_p(name: str, proj: str, col: str, epoch: int) -> LogicalPortContractSpec:
        return LogicalPortContractSpec(
            port_view_name=name,
            upstream_project_id=proj,
            upstream_wave_number=epoch,
            entity_name="hub_instrument",
            parent_hk_col="hk_instrument",
            exposed_fields=[_f(1, col, "UTF8_STRING", nullable=True)],
            contract_sha256=(proj[0] * 64),
        )

    ir = _consumer_ir()
    inst_eq = ir.mounted_contracts[0]
    assert inst_eq.hub_contract is not None
    eq_mc = inst_eq.model_copy(
        update={
            "upstream_project_id": "equities",
            "contract_epoch": 1,
            "hub_contract": inst_eq.hub_contract.model_copy(
                update={"owner_project_id": "equities", "target_schema_hint": "equities_core"}
            ),
            "logical_ports": [
                _mk_p("vw_port_equities_instrument", "equities", "px", 1),
                _mk_p("vw_port_shared_ranked", "equities", "old_c", 1),
            ],
        }
    )
    fi_mc = inst_eq.model_copy(
        update={
            "upstream_project_id": "fixed_income",
            "contract_epoch": 2,
            "contract_sha256": "b" * 64,
            "hub_contract": inst_eq.hub_contract.model_copy(
                update={"owner_project_id": "fixed_income", "target_schema_hint": "fi_core"}
            ),
            "logical_ports": [
                _mk_p("vw_port_fi_instrument", "fixed_income", "ytm", 2),
                _mk_p("vw_port_shared_ranked", "fixed_income", "new_c", 2),
            ],
        }
    )
    ir_two = ir.model_copy(update={"mounted_contracts": [eq_mc, fi_mc], "logical_ports": []})
    fed = resolve_federation_context(ir_two)
    assert fed.port_schemas["vw_port_equities_instrument"] == "equities_core"
    assert fed.port_schemas["vw_port_fi_instrument"] == "fi_core"
    assert fed.ports_by_name["vw_port_shared_ranked"].exposed_fields[0].name == "new_c"
    yml = DbtEmitter().emit(ir_two).files["models/mounted_upstream/schema.yml"]
    assert "schema: equities_core" in yml and "schema: fi_core" in yml

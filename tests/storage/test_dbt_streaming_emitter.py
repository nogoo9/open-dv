"""Behavioral tests for streaming sharded DbtEmitter (`WP-1B.5b` / Item 32).

Mock-free tests against real disk output, PyYAML, Jinja2, tracemalloc, and TargetEvalGate.
"""

from __future__ import annotations

import gc
import tracemalloc
from pathlib import Path

import jinja2
import pytest
import yaml

from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.vault_ir import (
    BridgeHopSpec,
    BusinessKeyPart,
    DraftField,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.storage import DbtEmitter, TargetEvalGate


def _ir_field(fid: int, name: str, ltype: str = "UTF8_STRING", *, nullable: bool = True) -> IRField:
    return IRField(
        field_id=fid,
        name=name,
        logical_type=ltype,  # type: ignore[arg-type]
        nullable=nullable,
        is_pii=False,
    )


def _bk(src_id: str, tbl_id: str, col_name: str) -> BusinessKeyPart:
    return BusinessKeyPart(
        table_id=tbl_id,
        col_name=col_name,
        source_id=src_id,
        key_tier="TIER_1_GLOBAL_STANDARD",
        bkcc_value="GLOBAL",
    )


def _build_multi_zone_ir() -> CertifiedVaultIR:
    """Build a compact CertifiedVaultIR spanning Z0, Z1, Z2, Z3, and Z4."""
    src_id = "src_core"
    tbl_id = f"{src_id}:acct"
    hints = PhysicalLayoutHints(cluster_by_cols=["hk_acct"])

    bronze = BronzeTableSpec(
        table_name="bronze_acct",
        source_id=src_id,
        source_table_id=tbl_id,
        columns=[
            _ir_field(1, "acct_id", nullable=False),
            _ir_field(2, "org_id", nullable=False),
            _ir_field(3, "acct_name"),
            _ir_field(4, "child_seq", "INT32", nullable=False),
        ],
    )
    hk_acct_recipe = HashRecipeSpec(
        target_col="hk_acct",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["acct_id"],
        sort_alphabetically=False,
        key_columns=["acct_id"],
    )
    hk_org_recipe = HashRecipeSpec(
        target_col="hk_org",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["org_id"],
        sort_alphabetically=False,
        key_columns=["org_id"],
    )
    hk_lnk_recipe = HashRecipeSpec(
        target_col="hk_acct_org",
        recipe_kind="LINK_HK",
        bkcc_literal="GLOBAL",
        source_columns=["acct_id", "org_id"],
        sort_alphabetically=False,
        key_columns=["acct_id", "org_id"],
    )
    hd_sat_recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["acct_name"],
        sort_alphabetically=True,
        key_columns=["hk_acct"],
    )
    stg = StagingViewSpec(
        view_name="stg_acct",
        source_id=src_id,
        source_table_id=tbl_id,
        col_lineage_mappings={
            "acct_id": "acct_id",
            "org_id": "org_id",
            "acct_name": "acct_name",
            "child_seq": "child_seq",
        },
        hash_recipes=[hk_acct_recipe, hk_org_recipe, hk_lnk_recipe, hd_sat_recipe],
        projected_fields=[
            _ir_field(1, "acct_id", nullable=False),
            _ir_field(2, "org_id", nullable=False),
            _ir_field(3, "acct_name"),
            _ir_field(4, "child_seq", "INT32", nullable=False),
        ],
    )
    hub_acct = CertifiedHubSpec(
        hub_name="hub_acct",
        zone_id="Z2",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[_bk(src_id, tbl_id, "acct_id")],
        source_bindings=[SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={"acct_id": "acct_id"})],
        columns=[
            _ir_field(1, "hk_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "acct_id", nullable=False),
            _ir_field(3, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(4, "rec_src", nullable=False),
        ],
        hash_recipe=hk_acct_recipe,
        physical_hints=hints,
    )
    hub_org = CertifiedHubSpec(
        hub_name="hub_org",
        zone_id="Z2",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[_bk(src_id, tbl_id, "org_id")],
        source_bindings=[SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={"org_id": "org_id"})],
        columns=[
            _ir_field(1, "hk_org", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "org_id", nullable=False),
            _ir_field(3, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(4, "rec_src", nullable=False),
        ],
        hash_recipe=hk_org_recipe,
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_org"]),
    )
    lnk = CertifiedLinkSpec(
        link_name="lnk_acct_org",
        zone_id="Z2",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_acct",
                fk_col_name="hk_acct",
                role_name="ACCT",
                source_col_names=["acct_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_org",
                fk_col_name="hk_org",
                role_name="ORG",
                source_col_names=["org_id"],
            ),
        ],
        source_bindings=[SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={})],
        columns=[
            _ir_field(1, "hk_acct_org", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "hk_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(3, "hk_org", "FIXED_BINARY_32", nullable=False),
            _ir_field(4, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(5, "rec_src", nullable=False),
        ],
        hash_recipe=hk_lnk_recipe,
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_acct_org"]),
    )
    sal = CertifiedLinkSpec(
        link_name="sal_acct",
        zone_id="Z3",
        link_kind="SAME_AS",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_acct",
                fk_col_name="hk_acct",
                role_name="MASTER",
                source_col_names=["acct_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_acct",
                fk_col_name="hk_org",
                role_name="DUP",
                source_col_names=["org_id"],
            ),
        ],
        source_bindings=[SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={})],
        columns=[
            _ir_field(1, "hk_sal_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "hk_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(3, "hk_org", "FIXED_BINARY_32", nullable=False),
            _ir_field(4, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(5, "rec_src", nullable=False),
        ],
        hash_recipe=hk_lnk_recipe,
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_sal_acct"]),
    )
    sat = CertifiedSatelliteSpec(
        sat_name="sat_acct_core",
        zone_id="Z2",
        sat_kind="STANDARD",
        parent_name="hub_acct",
        source_id=src_id,
        source_table_id=tbl_id,
        attributes=[DraftField(name="acct_name", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
        columns=[
            _ir_field(1, "hk_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(3, "rec_src", nullable=False),
            _ir_field(4, "hash_diff", "FIXED_BINARY_32", nullable=False),
            _ir_field(5, "acct_name"),
        ],
        hash_recipe=hd_sat_recipe,
        physical_hints=hints,
    )
    esat = CertifiedSatelliteSpec(
        sat_name="esat_acct_org",
        zone_id="Z2",
        sat_kind="ESAT",
        parent_name="lnk_acct_org",
        source_id=src_id,
        source_table_id=tbl_id,
        driving_keys=["hk_acct"],
        columns=[
            _ir_field(1, "hk_acct_org", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(3, "rec_src", nullable=False),
        ],
        physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_acct_org"]),
    )
    pit = PitBridgeSpec(
        object_name="pit_acct",
        object_kind="PIT",
        root_hub="hub_acct",
        target_satellites_or_links=["sat_acct_core"],
        grain_cols=["hk_acct"],
    )
    brg = PitBridgeSpec(
        object_name="brg_acct_org",
        object_kind="BRIDGE",
        root_hub="hub_acct",
        target_satellites_or_links=["lnk_acct_org"],
        grain_cols=["hk_acct"],
        hops=[BridgeHopSpec(link_name="lnk_acct_org", from_fk_col="hk_acct", to_fk_col="hk_org")],
        traversed_hk_cols=["hk_org"],
    )
    bv_sat = BusinessRuleSatSpec(
        sat_name="bv_sat_acct_norm",
        parent_name="hub_acct",
        parent_hk_col="hk_acct",
        rule_id="rule_acct_norm",
        inputs=[
            BusinessSatInputSpec(alias="hub", entity_name="hub_acct", join_kind="ANCHOR"),
            BusinessSatInputSpec(alias="core", entity_name="sat_acct_core", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="norm_name",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="core", column_name="acct_name"),
            )
        ],
        columns=[
            _ir_field(1, "hk_acct", "FIXED_BINARY_32", nullable=False),
            _ir_field(2, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
            _ir_field(3, "rec_src", nullable=False),
            _ir_field(4, "hash_diff", "FIXED_BINARY_32", nullable=False),
            _ir_field(5, "norm_name"),
        ],
    )
    mart = MartViewSpec(
        view_name="information_mart.mart_acct",
        zone_id="Z4",
        view_kind="CURRENT",
        root_entity="hub_acct",
        joined_entities=["sat_acct_core"],
        columns=[_ir_field(1, "acct_id", nullable=False), _ir_field(2, "acct_name")],
        select_exprs={"acct_id": "hub_acct.acct_id", "acct_name": "sat_acct_core.acct_name"},
    )
    return CertifiedVaultIR(
        project_id="proj-stream-test",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[bronze],
        staging_views=[stg],
        hubs=[hub_acct, hub_org],
        links=[lnk, sal],
        satellites=[sat, esat],
        pit_bridges=[pit, brg],
        business_rule_sats=[bv_sat],
        information_marts=[mart],
    )


def _build_scaled_ir(table_count: int) -> CertifiedVaultIR:
    """Build a multi-table Z0/Z1/Z2 CertifiedVaultIR for streaming memory checks."""
    bronzes: list[BronzeTableSpec] = []
    stagings: list[StagingViewSpec] = []
    hubs: list[CertifiedHubSpec] = []
    sats: list[CertifiedSatelliteSpec] = []
    for i in range(table_count):
        src_id = "src_scale"
        tbl_id = f"{src_id}:tbl_{i:04d}"
        bk = f"bk_{i:04d}"
        hk = f"hk_ent_{i:04d}"
        val = f"attr_{i:04d}"
        hub_name = f"hub_ent_{i:04d}"
        sat_name = f"sat_ent_{i:04d}"
        hk_recipe = HashRecipeSpec(
            target_col=hk,
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=[bk],
            sort_alphabetically=False,
            key_columns=[bk],
        )
        hd_recipe = HashRecipeSpec(
            target_col="hash_diff",
            recipe_kind="SAT_HASH_DIFF",
            source_columns=[val],
            sort_alphabetically=True,
            key_columns=[hk],
        )
        bronzes.append(
            BronzeTableSpec(
                table_name=f"bronze_tbl_{i:04d}",
                source_id=src_id,
                source_table_id=tbl_id,
                columns=[_ir_field(1, bk, nullable=False), _ir_field(2, val)],
            )
        )
        stagings.append(
            StagingViewSpec(
                view_name=f"stg_tbl_{i:04d}",
                source_id=src_id,
                source_table_id=tbl_id,
                col_lineage_mappings={bk: bk, val: val},
                hash_recipes=[hk_recipe, hd_recipe],
                projected_fields=[_ir_field(1, bk, nullable=False), _ir_field(2, val)],
            )
        )
        hubs.append(
            CertifiedHubSpec(
                hub_name=hub_name,
                zone_id="Z2",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[_bk(src_id, tbl_id, bk)],
                source_bindings=[SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={bk: bk})],
                columns=[
                    _ir_field(1, hk, "FIXED_BINARY_32", nullable=False),
                    _ir_field(2, bk, nullable=False),
                    _ir_field(3, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
                    _ir_field(4, "rec_src", nullable=False),
                ],
                hash_recipe=hk_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=[hk]),
            )
        )
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=sat_name,
                zone_id="Z2",
                sat_kind="STANDARD",
                parent_name=hub_name,
                source_id=src_id,
                source_table_id=tbl_id,
                attributes=[DraftField(name=val, logical_type="UTF8_STRING", nullable=True, is_pii=False)],
                columns=[
                    _ir_field(1, hk, "FIXED_BINARY_32", nullable=False),
                    _ir_field(2, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
                    _ir_field(3, "rec_src", nullable=False),
                    _ir_field(4, "hash_diff", "FIXED_BINARY_32", nullable=False),
                    _ir_field(5, val),
                ],
                hash_recipe=hd_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=[hk]),
            )
        )
    return CertifiedVaultIR(
        project_id="proj-scale",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=bronzes,
        staging_views=stagings,
        hubs=hubs,
        satellites=sats,
    )


def test_dbt_streaming_parity_and_lazy_bundle_view(tmp_path: Path) -> None:
    """Streaming disk output must match in-memory baseline byte-for-byte across all zones."""
    ir = _build_multi_zone_ir()
    mem_bundle = DbtEmitter().emit(ir, dbt_sql_dialect="duckdb")

    stream_dir = tmp_path / "dbt_stream"
    stream_bundle = DbtEmitter().emit(ir, dbt_sql_dialect="duckdb", output_dir=stream_dir)

    assert stream_bundle.z1_plain_sqls == {}
    assert stream_bundle.manifest == mem_bundle.manifest
    assert list(stream_bundle.files) == list(mem_bundle.files)
    assert len(stream_bundle.files) == len(mem_bundle.files)

    for rel, expected in mem_bundle.files.items():
        on_disk = (stream_dir / rel).read_text(encoding="utf-8")
        assert on_disk == expected
        assert stream_bundle.files[rel] == expected
        assert rel in stream_bundle.files

    assert stream_bundle.files.get("nonexistent.sql") is None
    with pytest.raises(KeyError):
        _ = stream_bundle.files["nonexistent.sql"]

    assert TargetEvalGate().verify_format_bundle("dbt", stream_dir, ir, dbt_sql_dialect="duckdb") == []


def test_dbt_streaming_bounded_ram_vs_in_memory(tmp_path: Path) -> None:
    """Streaming mode writes all models + schema.ymls to disk without holding rendered strings in RAM."""
    emitter = DbtEmitter()
    ir = _build_scaled_ir(250)
    stream_dir = tmp_path / "stream_250"

    # Warm up SQLGlot/dialect/pathlib caches before measuring steady-state heap retention.
    emitter.emit(ir, dbt_sql_dialect="duckdb")
    emitter.emit(_build_scaled_ir(2), dbt_sql_dialect="duckdb", output_dir=tmp_path / "warmup")
    gc.collect()

    tracemalloc.start()
    try:
        mem_before, _ = tracemalloc.get_traced_memory()
        mem_bundle = emitter.emit(ir, dbt_sql_dialect="duckdb")
        gc.collect()
        mem_after, _ = tracemalloc.get_traced_memory()
        mem_retained = mem_after - mem_before
        del mem_bundle
        gc.collect()

        stream_before, _ = tracemalloc.get_traced_memory()
        stream_bundle = emitter.emit(ir, dbt_sql_dialect="duckdb", output_dir=stream_dir)
        gc.collect()
        stream_after, _ = tracemalloc.get_traced_memory()
        stream_retained = stream_after - stream_before
    finally:
        tracemalloc.stop()

    total_disk_bytes = sum((stream_dir / rel).stat().st_size for rel in stream_bundle.files)
    assert len(stream_bundle.files) == 250 * 3 + 8  # 750 .sql + 5 schema.yml + 3 root files
    assert stream_bundle.z1_plain_sqls == {}
    # Retained heap growth from streaming (manifest paths only) is strictly smaller than
    # in-memory bundle retention and well below total emitted SQL + YAML payload size.
    assert stream_retained < mem_retained
    assert stream_retained < total_disk_bytes * 0.35

    mem_bundle = emitter.emit(ir, dbt_sql_dialect="duckdb")

    # Spot-check parity on first, middle, last models and all zone schema.yml files
    for rel in (
        "models/Z0_bronze/schema.yml",
        "models/Z1_staging/schema.yml",
        "models/Z2_raw_vault/schema.yml",
        "models/Z3_business_vault/schema.yml",
        "models/Z4_information_mart/schema.yml",
        "models/Z1_staging/stg_tbl_0000.sql",
        "models/Z2_raw_vault/hub_ent_0125.sql",
        "models/Z2_raw_vault/sat_ent_0249.sql",
    ):
        assert (stream_dir / rel).read_text(encoding="utf-8") == mem_bundle.files[rel]


def test_dbt_untrusted_identifiers_and_path_traversal_guards(tmp_path: Path) -> None:
    """Untrusted identifiers escape cleanly in YAML/Jinja; path traversal fails closed."""
    src_id = "src_untrusted"
    tbl_id = f"{src_id}:evil"
    tricky_col = "col: #1 'quoted' {{ x }} -- /* */"
    tricky_bronze = "bronze_Order's #1 {{ ref('x') }}"
    tricky_stg = "stg_Order's #1"
    tricky_hub = "hub_Order's"
    tricky_sat = "sat_Order's"

    hk_recipe = HashRecipeSpec(
        target_col="hk_order",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=[tricky_col],
        sort_alphabetically=False,
        key_columns=[tricky_col],
    )
    hd_recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=[tricky_col],
        sort_alphabetically=True,
        key_columns=["hk_order"],
    )
    ir = CertifiedVaultIR(
        project_id="proj-untrusted",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name=tricky_bronze,
                source_id=src_id,
                source_table_id=tbl_id,
                columns=[_ir_field(1, tricky_col, nullable=False)],
            )
        ],
        staging_views=[
            StagingViewSpec(
                view_name=tricky_stg,
                source_id=src_id,
                source_table_id=tbl_id,
                col_lineage_mappings={tricky_col: tricky_col},
                hash_recipes=[hk_recipe, hd_recipe],
                projected_fields=[_ir_field(1, tricky_col, nullable=False)],
            )
        ],
        hubs=[
            CertifiedHubSpec(
                hub_name=tricky_hub,
                zone_id="Z2",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[_bk(src_id, tbl_id, tricky_col)],
                source_bindings=[
                    SourceBindingSpec(source_id=src_id, table_id=tbl_id, col_mappings={tricky_col: tricky_col})
                ],
                columns=[
                    _ir_field(1, "hk_order", "FIXED_BINARY_32", nullable=False),
                    _ir_field(2, tricky_col, nullable=False),
                    _ir_field(3, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
                    _ir_field(4, "rec_src", nullable=False),
                ],
                hash_recipe=hk_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_order"]),
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name=tricky_sat,
                zone_id="Z2",
                sat_kind="STANDARD",
                parent_name=tricky_hub,
                source_id=src_id,
                source_table_id=tbl_id,
                attributes=[DraftField(name=tricky_col, logical_type="UTF8_STRING", nullable=False, is_pii=False)],
                columns=[
                    _ir_field(1, "hk_order", "FIXED_BINARY_32", nullable=False),
                    _ir_field(2, "load_dts", "TIMESTAMP_UTC_US", nullable=False),
                    _ir_field(3, "rec_src", nullable=False),
                    _ir_field(4, "hash_diff", "FIXED_BINARY_32", nullable=False),
                    _ir_field(5, tricky_col, nullable=False),
                ],
                hash_recipe=hd_recipe,
                physical_hints=PhysicalLayoutHints(cluster_by_cols=["hk_order"]),
            )
        ],
    )

    out_dir = tmp_path / "dbt_untrusted"
    DbtEmitter().emit(ir, dbt_sql_dialect="duckdb", output_dir=out_dir)
    assert TargetEvalGate().verify_format_bundle("dbt", out_dir, ir, dbt_sql_dialect="duckdb") == []

    z0 = yaml.safe_load((out_dir / "models/Z0_bronze/schema.yml").read_text(encoding="utf-8"))
    assert z0["sources"][0]["tables"][0]["name"] == tricky_bronze
    assert z0["sources"][0]["tables"][0]["columns"][0]["name"] == tricky_col

    z2 = yaml.safe_load((out_dir / "models/Z2_raw_vault/schema.yml").read_text(encoding="utf-8"))
    assert {m["name"] for m in z2["models"]} == {tricky_hub, tricky_sat}

    env = jinja2.Environment(autoescape=True)
    for sql_path in sorted(out_dir.rglob("*.sql")):
        env.parse(sql_path.read_text(encoding="utf-8"))

    # Path traversal and Windows reserved filenames fail closed without writing outside output_dir
    for bad_name in ("../escape", "sub/model", "sub\\model", "bad\x00name", "CON"):
        bad_ir = ir.model_copy(
            update={"staging_views": [ir.staging_views[0].model_copy(update={"view_name": bad_name})]}
        )
        with pytest.raises(OpenDVError) as exc_info:
            DbtEmitter().emit(bad_ir, dbt_sql_dialect="duckdb", output_dir=tmp_path / "bad_out")
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert not (tmp_path / "escape.sql").exists()

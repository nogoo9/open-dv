"""Slice 1.3 TDD suite: DuckDBProver hardening (Pass-1 RI unmasking, >5k digest RI,
retroactive bi-temporal history, same-applied_dts restatement, dirty-data parity & composite CDK).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import duckdb

from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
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
from opendv.storage.prover import DuckDbProverAdapter, run_all_dyn_invariants
from opendv.storage.prover._dyn_sat_hints import find_candidate_cdk
from opendv.storage.prover.duckdb_prover import open_duckdb_conn
from opendv.storage.prover.edge_batches import AdversarialBatchSummary
from opendv.storage.sql_compiler import SqlGlotVaultCompiler
from opendv.verifier import run_l1_codemods
from opendv.verifier.ports import VerifierContext
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates

_HINTS = PhysicalLayoutHints(cluster_by_cols=[])


def _triage_all(profiles: list[SourceProfile], target_ref: str = "modeled") -> list[ColumnTriageEntry]:
    return [
        ColumnTriageEntry(
            table_id=tbl.table_id,
            col_name=col.col_name,
            disposition="MODELED",
            target_ref=target_ref,
        )
        for prof in profiles
        for tbl in prof.tables
        for col in tbl.columns
    ]


def _build_bitemp_fund_ir() -> CertifiedVaultIR:
    """Build CertifiedVaultIR with bi-temporal Standard Sat + PIT + Current Mart + ESAT Intervals."""
    nav_type = DecimalType(precision=18, scale=2)
    b_nav_cols = [
        IRField(field_id=1, name="fund_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=2, name="applied_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=4, name="nav_usd", logical_type=nav_type, nullable=False, is_pii=False),
    ]
    b_mgr_cols = [
        IRField(field_id=1, name="fund_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=2, name="mgr_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=3, name="applied_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
    ]
    r_fund = HashRecipeSpec(
        target_col="hk_fund",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["fund_id"],
        sort_alphabetically=False,
        key_columns=["fund_id"],
    )
    r_mgr = HashRecipeSpec(
        target_col="hk_mgr",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["mgr_id"],
        sort_alphabetically=False,
        key_columns=["mgr_id"],
    )
    r_lnk = HashRecipeSpec(
        target_col="hk_fund_mgr",
        recipe_kind="LINK_HK",
        bkcc_literal="GLOBAL",
        source_columns=["fund_id", "mgr_id"],
        sort_alphabetically=False,
        key_columns=["fund_id", "mgr_id"],
    )
    r_hd_nav = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["nav_usd"],
        sort_alphabetically=True,
        key_columns=["hk_fund"],
    )
    return CertifiedVaultIR(
        project_id="proj_bitemp_hardening",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name="bronze_fund_nav",
                source_id="src_am",
                source_table_id="src_am:fund_nav",
                columns=b_nav_cols,
            ),
            BronzeTableSpec(
                table_name="bronze_fund_mgr",
                source_id="src_am",
                source_table_id="src_am:fund_mgr",
                columns=b_mgr_cols,
            ),
        ],
        staging_views=[
            StagingViewSpec(
                view_name="stg_fund_nav",
                source_id="src_am",
                source_table_id="src_am:fund_nav",
                col_lineage_mappings={c.name: c.name for c in b_nav_cols},
                hash_recipes=[r_fund, r_hd_nav],
                projected_fields=b_nav_cols,
            ),
            StagingViewSpec(
                view_name="stg_fund_mgr",
                source_id="src_am",
                source_table_id="src_am:fund_mgr",
                col_lineage_mappings={c.name: c.name for c in b_mgr_cols},
                hash_recipes=[r_fund, r_mgr, r_lnk],
                projected_fields=b_mgr_cols,
            ),
        ],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_fund",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_am:fund_nav",
                        col_name="fund_id",
                        source_id="src_am",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_am",
                        table_id="src_am:fund_nav",
                        col_mappings={"fund_id": "fund_id"},
                        hash_recipe=r_fund,
                    ),
                    SourceBindingSpec(
                        source_id="src_am",
                        table_id="src_am:fund_mgr",
                        col_mappings={"fund_id": "fund_id"},
                        hash_recipe=r_fund,
                    ),
                ],
                columns=[
                    IRField(field_id=1, name="hk_fund", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="fund_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                hash_recipe=r_fund,
                physical_hints=_HINTS,
            ),
            CertifiedHubSpec(
                hub_name="hub_mgr",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_am:fund_mgr",
                        col_name="mgr_id",
                        source_id="src_am",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_am",
                        table_id="src_am:fund_mgr",
                        col_mappings={"mgr_id": "mgr_id"},
                        hash_recipe=r_mgr,
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_mgr", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="mgr_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                hash_recipe=r_mgr,
                physical_hints=_HINTS,
            ),
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_fund_mgr",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_fund",
                        role_name="FUND",
                        fk_col_name="hk_fund",
                        source_col_names=["fund_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_mgr",
                        role_name="MGR",
                        fk_col_name="hk_mgr",
                        source_col_names=["mgr_id"],
                    ),
                ],
                driving_hub="hub_fund",
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_am",
                        table_id="src_am:fund_mgr",
                        col_mappings={"hk_fund": "hk_fund", "hk_mgr": "hk_mgr"},
                        hash_recipe=r_lnk,
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_fund_mgr", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="hk_fund", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=3, name="hk_mgr", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                hash_recipe=r_lnk,
                physical_hints=_HINTS,
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_fund_nav",
                sat_kind="STANDARD",
                parent_name="hub_fund",
                source_id="src_am",
                source_table_id="src_am:fund_nav",
                is_bitemporal=True,
                applied_dts_col="applied_dts",
                attributes=[DraftField(name="nav_usd", logical_type=nav_type, nullable=False, is_pii=False)],
                columns=[
                    IRField(field_id=1, name="hk_fund", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=5, name="applied_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=6, name="nav_usd", logical_type=nav_type, nullable=False, is_pii=False),
                ],
                hash_recipe=r_hd_nav,
                physical_hints=_HINTS,
            ),
            CertifiedSatelliteSpec(
                sat_name="esat_fund_mgr",
                sat_kind="ESAT",
                parent_name="lnk_fund_mgr",
                source_id="src_am",
                source_table_id="src_am:fund_mgr",
                is_bitemporal=True,
                applied_dts_col="applied_dts",
                driving_keys=["hk_fund"],
                columns=[
                    IRField(field_id=1, name="hk_fund_mgr", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="applied_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                ],
                physical_hints=_HINTS,
            ),
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_fund",
                object_kind="PIT",
                root_hub="hub_fund",
                target_satellites_or_links=["sat_fund_nav"],
                grain_cols=["hk_fund", "snapshot_dts"],
            )
        ],
        information_marts=[
            MartViewSpec(
                view_name="information_mart.vw_fund_current",
                zone_id="Z4",
                view_kind="CURRENT",
                root_entity="hub_fund",
                joined_entities=["sat_fund_nav"],
                columns=[
                    IRField(field_id=1, name="hk_fund", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="fund_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="nav_usd", logical_type=nav_type, nullable=True, is_pii=False),
                ],
                select_exprs={
                    "hk_fund": "hub_fund.hk_fund",
                    "fund_id": "hub_fund.fund_id",
                    "nav_usd": "sat_fund_nav.nav_usd",
                },
            ),
            MartViewSpec(
                view_name="business_vault.vw_esat_fund_mgr_intervals",
                zone_id="Z3",
                view_kind="ESAT_INTERVALS",
                root_entity="esat_fund_mgr",
                joined_entities=["lnk_fund_mgr"],
                columns=[
                    IRField(field_id=1, name="hk_fund_mgr", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="hk_fund", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=3, name="effective_from", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=4, name="effective_to", logical_type="TIMESTAMP_UTC_US", nullable=True, is_pii=False),
                    IRField(field_id=5, name="is_current", logical_type="BOOLEAN", nullable=False, is_pii=False),
                ],
                select_exprs={},
            ),
        ],
    )


def test_pass1_unmasks_cross_keyspace_link_fk_under_dv_dyn_007() -> None:
    """(a) Pass-1 catches UUID Link FK -> CODE_UPPER Hub BK (0.0 overlap) under DV-DYN-007."""
    cust_tbl = "src_crm:customers"
    ord_tbl = "src_oms:orders"

    profiles_mismatch = [
        SourceProfile(
            source_id="src_crm",
            schema_fingerprint="fp_crm_code",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=cust_tbl,
                    table_name="customers",
                    row_count_est=150,
                    columns=[
                        ColumnProfile(
                            col_name="customer_code",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=150,
                            format_shape="CODE_UPPER",
                            surrogate_score=0.0,
                            sample_values=["CUST-001", "CUST-002", "CUST-003"],
                        )
                    ],
                )
            ],
        ),
        SourceProfile(
            source_id="src_oms",
            schema_fingerprint="fp_oms_uuid",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=ord_tbl,
                    table_name="orders",
                    row_count_est=300,
                    columns=[
                        ColumnProfile(
                            col_name="order_id",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=300,
                            format_shape="CODE_UPPER",
                            surrogate_score=0.0,
                            sample_values=["ORD-101", "ORD-102", "ORD-103"],
                        ),
                        ColumnProfile(
                            col_name="customer_uuid",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=120,
                            format_shape="UUID",
                            surrogate_score=0.8,
                            sample_values=[
                                "550e8400-e29b-41d4-a716-446655440000",
                                "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
                                "f47ac10b-58cc-4372-a567-0e02b2c3d479",
                            ],
                        ),
                    ],
                )
            ],
            pk_containment_overlaps=[
                PkContainmentOverlap(
                    left_source_id="src_oms",
                    left_table_id=ord_tbl,
                    left_col="customer_uuid",
                    right_source_id="src_crm",
                    right_table_id=cust_tbl,
                    right_col="customer_code",
                    overlap_ratio=0.0,
                    compared_hashes=3,
                    left_cols=["customer_uuid"],
                    right_cols=["customer_code"],
                    confidence_tier="LOW_SUPPRESSED",
                    suppression_reasons=["sampled_mismatch"],
                )
            ],
        ),
    ]

    draft_bad = DraftVaultIR(
        project_id="proj_pass1_unmask",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_customer",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=cust_tbl,
                        col_name="customer_code",
                        source_id="src_crm",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_crm",
                        table_id=cust_tbl,
                        col_mappings={"customer_code": "customer_code"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=ord_tbl,
                        col_name="order_id",
                        source_id="src_oms",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_oms",
                        table_id=ord_tbl,
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_customer",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_order",
                        fk_col_name="hk_order",
                        role_name="ORDER",
                        source_col_names=["order_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_customer",
                        fk_col_name="hk_customer",
                        role_name="CUSTOMER",
                        source_col_names=["customer_uuid"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_oms",
                        table_id=ord_tbl,
                        col_mappings={"hk_order": "order_id", "hk_customer": "customer_uuid"},
                    )
                ],
            )
        ],
        column_triage=_triage_all(profiles_mismatch),
    )
    _, cert_bad, _ = run_l1_codemods(draft_bad, profiles=profiles_mismatch)

    # Pass-1 schema proof alone (source_rows_by_table=None) MUST fail DV-DYN-007, even when
    # pk_containment_overlaps is empty (normal profiler output for 0.0 overlap) or LOW_SUPPRESSED.
    prover = DuckDbProverAdapter()
    rep_with_overlap = prover.prove(cert_bad, profiles_mismatch, source_rows_by_table=None)
    assert rep_with_overlap.schema_proof_results["DV-DYN-007"] is False
    assert rep_with_overlap.dyn_results["DV-DYN-007"] is False
    d7_ce = [c for c in rep_with_overlap.counterexamples if c.get("rule_id") == "DV-DYN-007"]
    assert d7_ce
    assert d7_ce[0].get("entity_name") == "lnk_order_customer"
    assert d7_ce[0].get("hub_name") == "hub_customer"

    profiles_no_overlap_dto = [
        profiles_mismatch[0],
        profiles_mismatch[1].model_copy(update={"pk_containment_overlaps": []}),
    ]
    rep_shape_only = prover.prove(cert_bad, profiles_no_overlap_dto, source_rows_by_table=None)
    assert rep_shape_only.schema_proof_results["DV-DYN-007"] is False
    assert rep_shape_only.dyn_results["DV-DYN-007"] is False

    # Backward-compatibility check: valid CODE_UPPER -> CODE_UPPER sample-slice skew still seeds
    profiles_compatible = [
        profiles_mismatch[0],
        SourceProfile(
            source_id="src_oms",
            schema_fingerprint="fp_oms_code",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=ord_tbl,
                    table_name="orders",
                    row_count_est=300,
                    columns=[
                        profiles_mismatch[1].tables[0].columns[0],
                        ColumnProfile(
                            col_name="customer_uuid",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=120,
                            format_shape="CODE_UPPER",
                            surrogate_score=0.0,
                            sample_values=["CUST-099", "CUST-100", "CUST-101"],
                        ),
                    ],
                )
            ],
        ),
    ]
    rep_compat = prover.prove(cert_bad, profiles_compatible, source_rows_by_table=None)
    assert rep_compat.schema_proof_results["DV-DYN-007"] is True
    assert rep_compat.dyn_results["DV-DYN-007"] is True


def test_pass2_gt5k_digest_backed_ri_upgrades_status_and_catches_uncapped_orphans() -> None:
    """(b) >5,000-row parent Hub upgrades SKIPPED_PARTIAL_SAMPLE -> PASS_SAMPLE_BOUNDED on valid
    salted target_key_digests, fails DV-DYN-007/006 on uncapped orphan, and stays skipped if capped.
    """
    from opendv.models.key_digests import canonicalize_key_value, digest_scalar, normalize_salt

    sec_tbl = "src_ref:securities"
    hold_tbl = "src_pos:holdings"
    price_tbl = "src_mkt:prices"
    salt_hex = "a1b2c3d4" * 8
    salt_bytes = normalize_salt(salt_hex)

    profiles = [
        SourceProfile(
            source_id="src_ref",
            schema_fingerprint="fp_sec_6k",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=sec_tbl,
                    table_name="securities",
                    row_count_est=6000,
                    columns=[
                        ColumnProfile(
                            col_name="ticker",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=6000,
                            format_shape="CODE_UPPER",
                            sample_values=["SEC-0001", "SEC-0002", "SEC-0003"],
                        )
                    ],
                )
            ],
        ),
        SourceProfile(
            source_id="src_pos",
            schema_fingerprint="fp_hold_small",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=hold_tbl,
                    table_name="holdings",
                    row_count_est=2,
                    columns=[
                        ColumnProfile(
                            col_name="holding_id",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=2,
                            format_shape="CODE_UPPER",
                            sample_values=["H-001", "H-002"],
                        ),
                        ColumnProfile(
                            col_name="ticker",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=2,
                            format_shape="CODE_UPPER",
                            sample_values=["SEC-0001", "SEC-0002"],
                        ),
                    ],
                )
            ],
        ),
        SourceProfile(
            source_id="src_mkt",
            schema_fingerprint="fp_prices_small",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=price_tbl,
                    table_name="prices",
                    row_count_est=2,
                    columns=[
                        ColumnProfile(
                            col_name="ticker",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=2,
                            format_shape="CODE_UPPER",
                            sample_values=["SEC-0001", "SEC-0002"],
                        ),
                        ColumnProfile(
                            col_name="close_px",
                            sql_type="DECIMAL(18,2)",
                            nullable=False,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=2,
                            format_shape="DECIMAL",
                            sample_values=["101.25", "202.50"],
                        ),
                    ],
                )
            ],
        ),
    ]

    draft = DraftVaultIR(
        project_id="proj_digest_ri",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_security",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=sec_tbl,
                        col_name="ticker",
                        source_id="src_ref",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_ref", table_id=sec_tbl, col_mappings={"ticker": "ticker"}
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_holding",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=hold_tbl,
                        col_name="holding_id",
                        source_id="src_pos",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_pos",
                        table_id=hold_tbl,
                        col_mappings={"holding_id": "holding_id"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_holding_security",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_holding",
                        fk_col_name="hk_holding",
                        role_name="HOLDING",
                        source_col_names=["holding_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_security",
                        fk_col_name="hk_security",
                        role_name="SECURITY",
                        source_col_names=["ticker"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_pos",
                        table_id=hold_tbl,
                        col_mappings={"hk_holding": "holding_id", "hk_security": "ticker"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_security_price",
                sat_kind="STANDARD",
                parent_name="hub_security",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_mkt",
                        table_id=price_tbl,
                        col_mappings={"hk_security": "ticker", "close_px": "close_px"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="close_px",
                        logical_type=DecimalType(precision=18, scale=2),
                        nullable=False,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=_triage_all(profiles),
    )
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)

    # Parent sample holds only first 200 rows; children reference SEC-5500 & SEC-5999 (unsampled!)
    sampled_sec_rows = [{"ticker": f"SEC-{i:04d}"} for i in range(1, 201)]
    full_6k_digests = sorted(
        digest_scalar(
            canonicalize_key_value(
                f"SEC-{i:04d}", sql_type="VARCHAR", format_shape="CODE_UPPER", is_pk=True
            )
            or "",
            salt_bytes=salt_bytes,
        )
        for i in range(1, 6001)
    )
    rows_valid = {
        sec_tbl: sampled_sec_rows,
        hold_tbl: [
            {"holding_id": "H-001", "ticker": "SEC-0010"},
            {"holding_id": "H-002", "ticker": "SEC-5500"},
        ],
        price_tbl: [
            {"ticker": "SEC-0010", "close_px": Decimal("101.25")},
            {"ticker": "SEC-5999", "close_px": Decimal("202.50")},
        ],
    }
    flags = {sec_tbl: False, hold_tbl: True, price_tbl: True}
    prover = DuckDbProverAdapter()

    # 1. Without digests: incomplete parent falls back to SKIPPED_PARTIAL_SAMPLE
    rep_no_digests = prover.prove(
        cert_ir, profiles, source_rows_by_table=rows_valid, table_sample_flags=flags
    )
    assert rep_no_digests.real_data_proof_results["DV-DYN-007"].status == "SKIPPED_PARTIAL_SAMPLE"
    assert rep_no_digests.real_data_proof_results["DV-DYN-006"].status == "SKIPPED_PARTIAL_SAMPLE"

    # 2. With uncapped 6,000 salted digests via VerifierContext: upgrades to PASS_SAMPLE_BOUNDED
    digests_map = {sec_tbl: {"ticker": full_6k_digests}}
    v_rep = run_v1_to_v6_gates(
        cert_ir,
        VerifierContext(
            profiles=profiles,
            source_rows_by_table=rows_valid,
            table_sample_flags=flags,
            target_key_digests_by_table=digests_map,
            proving_salt=salt_hex,
        ),
        prover=prover,
        include_v6b=False,
    )
    assert v_rep.passed is True, v_rep.v1_v6_diagnostics
    assert v_rep.real_data_proof["DV-DYN-007"].status == "PASS_SAMPLE_BOUNDED"
    assert "lnk_holding_security->hub_security" in v_rep.real_data_proof["DV-DYN-007"].verified_edges
    assert v_rep.real_data_proof["DV-DYN-006"].status == "PASS_SAMPLE_BOUNDED"
    assert "sat_security_price->hub_security" in v_rep.real_data_proof["DV-DYN-006"].verified_edges

    # 3. Orphan FK ('SEC-9999') against uncapped (<10,000) parent digest set -> FAIL DV-DYN-007
    rows_orphan = {
        **rows_valid,
        hold_tbl: [
            {"holding_id": "H-001", "ticker": "SEC-5500"},
            {"holding_id": "H-003", "ticker": "SEC-9999"},
        ],
    }
    rep_orphan = prover.prove(
        cert_ir,
        profiles,
        source_rows_by_table=rows_orphan,
        table_sample_flags=flags,
        target_key_digests_by_table=digests_map,
        proving_salt=salt_hex,
    )
    assert rep_orphan.real_data_proof_results["DV-DYN-007"].status == "FAIL"
    assert rep_orphan.dyn_results["DV-DYN-007"] is False
    assert any(
        c.get("rule_id") == "DV-DYN-007" and c.get("entity_name") == "lnk_holding_security"
        for c in rep_orphan.counterexamples
    )

    # 4. Capped parent digest set (>=10,000 keys): missing digest avoids false FAIL -> SKIPPED
    capped_10k_digests = sorted(
        digest_scalar(
            canonicalize_key_value(
                f"SEC-{i:05d}", sql_type="VARCHAR", format_shape="CODE_UPPER", is_pk=True
            )
            or "",
            salt_bytes=salt_bytes,
        )
        for i in range(1, 10001)
    )
    profiles_15k = [
        profiles[0].model_copy(
            update={"tables": [profiles[0].tables[0].model_copy(update={"row_count_est": 15000})]}
        ),
        *profiles[1:],
    ]
    rows_beyond_cap = {
        **rows_valid,
        hold_tbl: [{"holding_id": "H-001", "ticker": "SEC-12500"}],
        price_tbl: [{"ticker": "SEC-00010", "close_px": Decimal("101.25")}],
    }
    rep_capped = prover.prove(
        cert_ir,
        profiles_15k,
        source_rows_by_table=rows_beyond_cap,
        table_sample_flags=flags,
        target_key_digests_by_table={sec_tbl: {"ticker": capped_10k_digests}},
        capped_digest_keys_by_table={sec_tbl: ["ticker"]},
        proving_salt=salt_hex,
    )
    assert rep_capped.real_data_proof_results["DV-DYN-007"].status == "SKIPPED_PARTIAL_SAMPLE"
    assert rep_capped.dyn_results["DV-DYN-007"] is True


def test_retroactive_bitemporal_late_arrival_passes_dv_dyn_008_and_updates_pit_and_intervals() -> None:
    """(c) Retroactive late-arrival (applied_dts_t2 < applied_dts_t1, load_dts_t2 > load_dts_t1)
    passes DV-DYN-008 even when retroactive payload matches future row, while updating PIT/intervals.
    """
    ir = _build_bitemp_fund_ir()
    bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)

    t_app_01 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    t_app_10 = datetime(2026, 1, 10, 0, 0, tzinfo=UTC)
    t_app_20 = datetime(2026, 1, 20, 0, 0, tzinfo=UTC)
    t_load_1 = datetime(2026, 1, 20, 10, 0, tzinfo=UTC)
    t_load_2 = datetime(2026, 1, 25, 10, 0, tzinfo=UTC)

    conn = open_duckdb_conn()
    try:
        for stmt in bundle.ddl_statements:
            conn.execute(stmt)

        # Run 1 (load_dts = Jan 20): initial history on Jan 01 (100.00) and Jan 20 (110.00)
        conn.executemany(
            "INSERT INTO bronze.bronze_fund_nav VALUES (?, ?, ?, ?)",
            [
                ["F1", t_app_01, t_load_1, Decimal("100.00")],
                ["F1", t_app_20, t_load_1, Decimal("110.00")],
            ],
        )
        conn.execute(
            "INSERT INTO bronze.bronze_fund_mgr VALUES (?, ?, ?, ?)",
            ["F1", "MGR-B", t_app_20, t_load_1],
        )
        for stmt in bundle.dml_statements:
            conn.execute(stmt)

        # Run 2 (load_dts = Jan 25 > Jan 20): retroactive arrival for Jan 10 (< Jan 20)
        # setting nav_usd = 110.00 (same hash_diff as pre-existing Jan 20 row!) + MGR-A on Jan 10
        conn.execute(
            "INSERT INTO bronze.bronze_fund_nav VALUES (?, ?, ?, ?)",
            ["F1", t_app_10, t_load_2, Decimal("110.00")],
        )
        conn.execute(
            "INSERT INTO bronze.bronze_fund_mgr VALUES (?, ?, ?, ?)",
            ["F1", "MGR-A", t_app_10, t_load_2],
        )
        for stmt in bundle.dml_statements:
            conn.execute(stmt)

        summary = AdversarialBatchSummary()
        res, ce = run_all_dyn_invariants(
            conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, summary
        )
        assert res["DV-DYN-008"] is True, ce
        assert all(res.values()), (res, ce)

        # PIT accurately resolves Jan 01 -> 100.00, retroactive Jan 10 -> 110.00, Jan 20 -> 110.00
        pit_navs = conn.execute(
            "SELECT STRFTIME(p.snapshot_dts AT TIME ZONE 'UTC', '%Y-%m-%d'), s.nav_usd "
            "FROM business_vault.pit_fund AS p "
            "INNER JOIN raw_vault.sat_fund_nav AS s "
            "ON s.hk_fund = p.sat_fund_nav_hk "
            "AND s.load_dts = p.sat_fund_nav_load_dts "
            "AND s.applied_dts = p.sat_fund_nav_applied_dts "
            "ORDER BY p.snapshot_dts ASC"
        ).fetchall()
        by_snap = {str(d): Decimal(str(v)) for d, v in pit_navs}
        assert by_snap["2026-01-01"] == Decimal("100.00")
        assert by_snap["2026-01-10"] == Decimal("110.00")
        assert by_snap["2026-01-20"] == Decimal("110.00")

        # ESAT intervals accurately stitch [Jan 10, Jan 20) -> MGR-A and [Jan 20, NULL) -> MGR-B
        iv_rows = conn.execute(
            "SELECT STRFTIME(effective_from AT TIME ZONE 'UTC', '%Y-%m-%d'), "
            "STRFTIME(effective_to AT TIME ZONE 'UTC', '%Y-%m-%d'), is_current "
            "FROM business_vault.vw_esat_fund_mgr_intervals ORDER BY effective_from ASC"
        ).fetchall()
        assert iv_rows == [
            ("2026-01-10", "2026-01-20", False),
            ("2026-01-20", None, True),
        ]

        # Adversarial guard: consecutive identical hash_diff inserted at non-decreasing load_dts
        # (applied=Jan 25, load=Jan 26 >= Jan 20) MUST still fail DV-DYN-008!
        t_app_25 = datetime(2026, 1, 25, 0, 0, tzinfo=UTC)
        t_load_3 = datetime(2026, 1, 26, 10, 0, tzinfo=UTC)
        conn.execute(
            "INSERT INTO raw_vault.sat_fund_nav "
            "SELECT hk_fund, ?, rec_src, hash_diff, ?, nav_usd "
            "FROM raw_vault.sat_fund_nav WHERE applied_dts = ?",
            [t_load_3, t_app_25, t_app_20],
        )
        res_dup, ce_dup = run_all_dyn_invariants(
            conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, summary
        )
        assert res_dup["DV-DYN-008"] is False
        assert any(c.get("rule_id") == "DV-DYN-008" for c in ce_dup)
    finally:
        conn.close()


def test_same_applied_dts_restatement_enforces_max_load_dts_tiebreak_in_dv_dyn_015_and_current_mart() -> None:
    """(d) Same-applied_dts restatement (applied_dts_t3 == applied_dts_t1, load_dts_t3 > load_dts_t1)
    resolves MAX(load_dts) in vw_*_current & pit_*, and DV-DYN-015 fails if PIT points to stale T1.
    """
    ir = _build_bitemp_fund_ir()
    t_app_20 = datetime(2026, 1, 20, 0, 0, tzinfo=UTC)
    t_load_1 = datetime(2026, 1, 20, 10, 0, tzinfo=UTC)
    t_load_3 = datetime(2026, 1, 26, 15, 0, tzinfo=UTC)

    # First verify full DuckDbProverAdapter (Pass 1 Batch-4 probes + Pass 2 real rows) passes 15/15
    rows_restated = {
        "src_am:fund_nav": [
            {"fund_id": "F1", "applied_dts": t_app_20, "load_dts": t_load_1, "nav_usd": Decimal("110.00")},
            {"fund_id": "F1", "applied_dts": t_app_20, "load_dts": t_load_3, "nav_usd": Decimal("125.50")},
        ],
        "src_am:fund_mgr": [
            {"fund_id": "F1", "mgr_id": "MGR-A", "applied_dts": t_app_20, "load_dts": t_load_1},
        ],
    }
    rep = DuckDbProverAdapter().prove(
        ir,
        [],
        source_rows_by_table=rows_restated,
        table_sample_flags={"src_am:fund_nav": True, "src_am:fund_mgr": True},
    )
    assert all(rep.dyn_results.values()), (rep.dyn_results, rep.counterexamples)

    # Now verify vw_fund_current & pit_fund tie-breaking and negative DV-DYN-015 corruption detection
    bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    conn = open_duckdb_conn()
    try:
        for stmt in bundle.ddl_statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT INTO bronze.bronze_fund_mgr VALUES (?, ?, ?, ?)",
            ["F1", "MGR-A", t_app_20, t_load_1],
        )
        conn.execute(
            "INSERT INTO bronze.bronze_fund_nav VALUES (?, ?, ?, ?)",
            ["F1", t_app_20, t_load_1, Decimal("110.00")],
        )
        for stmt in bundle.dml_statements:
            conn.execute(stmt)

        # Incremental Run 2: same applied_dts = Jan 20 restated at load_dts = Jan 26 to 125.50
        conn.execute(
            "INSERT INTO bronze.bronze_fund_nav VALUES (?, ?, ?, ?)",
            ["F1", t_app_20, t_load_3, Decimal("125.50")],
        )
        for stmt in bundle.dml_statements:
            conn.execute(stmt)

        # Both historical versions coexist in sat_fund_nav at applied_dts = Jan 20
        sat_versions = conn.execute(
            "SELECT STRFTIME(load_dts AT TIME ZONE 'UTC', '%Y-%m-%dT%H:%M:%SZ'), nav_usd "
            "FROM raw_vault.sat_fund_nav "
            "WHERE applied_dts = ? ORDER BY load_dts ASC",
            [t_app_20],
        ).fetchall()
        assert len(sat_versions) == 2
        assert [Decimal(str(r[1])) for r in sat_versions] == [Decimal("110.00"), Decimal("125.50")]

        # vw_fund_current selects MAX(load_dts) -> 125.50
        cur_row = conn.execute(
            "SELECT fund_id, nav_usd FROM information_mart.vw_fund_current"
        ).fetchall()
        assert cur_row == [("F1", Decimal("125.50"))]

        summary = AdversarialBatchSummary()
        res_ok, ce_ok = run_all_dyn_invariants(
            conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, summary
        )
        assert res_ok["DV-DYN-015"] is True, ce_ok

        # Corrupt pit_fund to point to stale t_load_1 (which STILL has MAX(applied_dts) = t_app_20!)
        conn.execute(
            "UPDATE business_vault.pit_fund SET sat_fund_nav_load_dts = ? WHERE snapshot_dts = ?",
            [t_load_1, t_app_20],
        )
        res_stale, ce_stale = run_all_dyn_invariants(
            conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, summary
        )
        assert res_stale["DV-DYN-015"] is False
        assert any(c.get("rule_id") == "DV-DYN-015" for c in ce_stale)
    finally:
        conn.close()


def test_dirty_data_whitespace_case_empty_string_and_zero_key_parity() -> None:
    """(e) Dirty-data Bronze canonicalization probe + end-to-end Hub/Sat/Mart dedup & Zero-Key parity."""
    from opendv.storage.prover._dirty_probes import probe_dirty_bronze_canonicalization_parity

    conn_probe = open_duckdb_conn()
    try:
        assert probe_dirty_bronze_canonicalization_parity(conn_probe) is True
    finally:
        conn_probe.close()

    tbl_id = "src_dirty:counterparties"
    profiles = [
        SourceProfile(
            source_id="src_dirty",
            schema_fingerprint="fp_dirty",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=tbl_id,
                    table_name="counterparties",
                    row_count_est=8,
                    columns=[
                        ColumnProfile(
                            col_name="lei_code",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.1,
                            distinct_count_est=2,
                            format_shape="CODE_UPPER",
                            sample_values=["  acme-01 ", "ACME-01"],
                        ),
                        ColumnProfile(
                            col_name="legal_name",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=2,
                            sample_values=["  Acme Corp  ", "Acme Corp"],
                        ),
                    ],
                )
            ],
        )
    ]
    draft = DraftVaultIR(
        project_id="proj_dirty_parity",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_counterparty",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tbl_id,
                        col_name="lei_code",
                        source_id="src_dirty",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_dirty",
                        table_id=tbl_id,
                        col_mappings={"lei_code": "lei_code"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_counterparty_core",
                sat_kind="STANDARD",
                parent_name="hub_counterparty",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_dirty",
                        table_id=tbl_id,
                        col_mappings={"hk_counterparty": "lei_code", "legal_name": "legal_name"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="legal_name", logical_type="UTF8_STRING", nullable=True, is_pii=False
                    )
                ],
            )
        ],
        column_triage=_triage_all(profiles),
    )
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)

    dirty_rows: list[dict[str, Any]] = [
        {"lei_code": "  acme-01 \t\r\n", "legal_name": "  Acme Corp\r\nHQ  "},
        {"lei_code": "ACME-01", "legal_name": "Acme Corp\nHQ"},
        {"lei_code": "\tacme-01  ", "legal_name": "Acme Corp\nHQ"},
        {"lei_code": "", "legal_name": "Blank Key"},
        {"lei_code": "   \t\r\n ", "legal_name": "Whitespace Key"},
        {"lei_code": None, "legal_name": "Null Key"},
        {"lei_code": " -1 ", "legal_name": "Unknown Sentinel"},
        {"lei_code": " -2\n", "legal_name": "Error Sentinel"},
    ]
    rep = DuckDbProverAdapter().prove(
        cert_ir,
        profiles,
        source_rows_by_table={tbl_id: dirty_rows},
        table_sample_flags={tbl_id: True},
    )
    assert all(rep.dyn_results.values()), (rep.dyn_results, rep.counterexamples)

    # Verify physical Z2 Hub has exactly 3 rows (1 canonical 'ACME-01' + 2 Zero Keys) and Z4 Mart has 1
    bundle = SqlGlotVaultCompiler("duckdb_local").compile(cert_ir)
    conn = open_duckdb_conn()
    try:
        for stmt in bundle.ddl_statements:
            conn.execute(stmt)
        bronze_tbl = cert_ir.bronze_tables[0].table_name
        conn.executemany(
            f"INSERT INTO bronze.{bronze_tbl} (lei_code, legal_name) VALUES (?, ?)",
            [[r["lei_code"], r["legal_name"]] for r in dirty_rows],
        )
        for stmt in bundle.dml_statements:
            conn.execute(stmt)
        hub_bks = [
            r[0]
            for r in conn.execute(
                "SELECT lei_code FROM raw_vault.hub_counterparty ORDER BY lei_code"
            ).fetchall()
        ]
        assert hub_bks == ["ACME-01", "ERROR", "UNKNOWN"]
        mart_bks = [
            r[0]
            for r in conn.execute(
                "SELECT lei_code FROM information_mart.vw_counterparty_current"
            ).fetchall()
        ]
        assert mart_bks == ["ACME-01"]
    finally:
        conn.close()


def test_two_column_composite_cdk_discovery_and_effective_time_priority() -> None:
    """(f) find_candidate_cdk discovers 2-column composite MAS keys when no single column is unique,
    and probe_bitemporal_applied_dts prioritizes effective_from over updated_at.
    """
    tbl_id = "src_trd:allocations"
    ts_load = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    b_cols = [
        IRField(field_id=1, name="order_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=2, name="line_no", logical_type="INT32", nullable=False, is_pii=False),
        IRField(field_id=3, name="sub_line_code", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=4, name="alloc_qty", logical_type="INT32", nullable=False, is_pii=False),
        IRField(field_id=5, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
    ]
    r_ord = HashRecipeSpec(
        target_col="hk_order",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["order_id"],
        sort_alphabetically=False,
        key_columns=["order_id"],
    )
    r_hd = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["alloc_qty", "line_no", "sub_line_code"],
        sort_alphabetically=True,
        key_columns=["hk_order"],
    )
    sat_alloc = CertifiedSatelliteSpec(
        sat_name="sat_order_alloc",
        sat_kind="STANDARD",
        parent_name="hub_order",
        source_id="src_trd",
        source_table_id=tbl_id,
        source_bindings=[
            SourceBindingSpec(
                source_id="src_trd",
                table_id=tbl_id,
                col_mappings={c.name: c.name for c in b_cols if c.name != "load_dts"},
            )
        ],
        attributes=[
            DraftField(name="line_no", logical_type="INT32", nullable=False, is_pii=False),
            DraftField(name="sub_line_code", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            DraftField(name="alloc_qty", logical_type="INT32", nullable=False, is_pii=False),
        ],
        columns=[
            IRField(field_id=1, name="hk_order", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=5, name="line_no", logical_type="INT32", nullable=False, is_pii=False),
            IRField(field_id=6, name="sub_line_code", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            IRField(field_id=7, name="alloc_qty", logical_type="INT32", nullable=False, is_pii=False),
        ],
        hash_recipe=r_hd,
        physical_hints=_HINTS,
    )
    stg_alloc = StagingViewSpec(
        view_name="stg_alloc",
        source_id="src_trd",
        source_table_id=tbl_id,
        col_lineage_mappings={c.name: c.name for c in b_cols},
        hash_recipes=[r_ord, r_hd],
        projected_fields=b_cols,
    )
    ir = CertifiedVaultIR(
        project_id="proj_comp_cdk",
        ontology_version="1.0",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name="bronze_alloc", source_id="src_trd", source_table_id=tbl_id, columns=b_cols
            )
        ],
        staging_views=[stg_alloc],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_order",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tbl_id,
                        col_name="order_id",
                        source_id="src_trd",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_trd",
                        table_id=tbl_id,
                        col_mappings={"order_id": "order_id"},
                        hash_recipe=r_ord,
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_order", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="order_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                hash_recipe=r_ord,
                physical_hints=_HINTS,
            )
        ],
        satellites=[sat_alloc],
    )

    # 2x2 grid: neither line_no (1,1,2,2) nor sub_line_code (A,B,A,B) nor alloc_qty (10,10,10,10)
    # is unique alone, so only 2-column composite ['line_no', 'sub_line_code'] restores uniqueness!
    alloc_rows = [
        {"order_id": "ORD-1", "line_no": 1, "sub_line_code": "A", "alloc_qty": 10, "load_dts": ts_load},
        {"order_id": "ORD-1", "line_no": 1, "sub_line_code": "B", "alloc_qty": 20, "load_dts": ts_load},
        {"order_id": "ORD-1", "line_no": 2, "sub_line_code": "A", "alloc_qty": 10, "load_dts": ts_load},
        {"order_id": "ORD-1", "line_no": 2, "sub_line_code": "B", "alloc_qty": 20, "load_dts": ts_load},
    ]

    bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    conn = duckdb.connect(":memory:")
    try:
        for stmt in bundle.ddl_statements:
            conn.execute(stmt)
        conn.executemany(
            "INSERT INTO bronze.bronze_alloc VALUES (?, ?, ?, ?, ?)",
            [[r["order_id"], r["line_no"], r["sub_line_code"], r["alloc_qty"], r["load_dts"]] for r in alloc_rows],
        )
        z00 = "UNHEX(REPEAT('00', 32))"
        zff = "UNHEX(REPEAT('ff', 32))"
        cdk = find_candidate_cdk(
            conn,
            sat_alloc,
            "raw_vault.sat_order_alloc",
            "hk_order, load_dts",
            stg_alloc,
            ("staging.stg_alloc", "src.hk_order, src.load_dts", f"src.hk_order <> {z00} AND src.hk_order <> {zff}", "hash_diff"),
            (False, True),
            {},
        )
        assert cdk == ["line_no", "sub_line_code"]
    finally:
        conn.close()

    rep_cdk = DuckDbProverAdapter().prove(
        ir, [], source_rows_by_table={tbl_id: alloc_rows}, table_sample_flags={tbl_id: True}
    )
    assert rep_cdk.real_data_proof_results["DV-DYN-004"].status == "FAIL"
    hints = [c for c in rep_cdk.counterexamples if c.get("rule_id") == "DV-DYN-004" and "remediation_hint" in c]
    assert hints
    assert hints[0].get("candidate_cdk") == "line_no,sub_line_code"
    assert "child_dependent_keys=['line_no', 'sub_line_code']" in str(hints[0]["remediation_hint"])

    # Effective-time priority: effective_from beats updated_at when both restore uniqueness
    b_eff_cols = [
        IRField(field_id=1, name="order_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=2, name="status", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(field_id=3, name="updated_at", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=4, name="effective_from", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=5, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
    ]
    r_hd_eff = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["status"],
        sort_alphabetically=True,
        key_columns=["hk_order"],
    )
    ir_eff = ir.model_copy(
        update={
            "bronze_tables": [
                BronzeTableSpec(
                    table_name="bronze_alloc", source_id="src_trd", source_table_id=tbl_id, columns=b_eff_cols
                )
            ],
            "staging_views": [
                StagingViewSpec(
                    view_name="stg_alloc",
                    source_id="src_trd",
                    source_table_id=tbl_id,
                    col_lineage_mappings={c.name: c.name for c in b_eff_cols},
                    hash_recipes=[r_ord, r_hd_eff],
                    projected_fields=b_eff_cols,
                )
            ],
            "satellites": [
                CertifiedSatelliteSpec(
                    sat_name="sat_order_status",
                    sat_kind="STANDARD",
                    parent_name="hub_order",
                    source_id="src_trd",
                    source_table_id=tbl_id,
                    attributes=[
                        DraftField(name="status", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                        DraftField(name="updated_at", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                        DraftField(name="effective_from", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    ],
                    columns=[
                        IRField(field_id=1, name="hk_order", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                        IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                        IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                        IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                        IRField(field_id=5, name="status", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                        IRField(field_id=6, name="updated_at", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                        IRField(field_id=7, name="effective_from", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    ],
                    hash_recipe=r_hd_eff,
                    physical_hints=_HINTS,
                )
            ],
        }
    )
    eff_rows = [
        {
            "order_id": "ORD-1",
            "status": "NEW",
            "updated_at": datetime(2026, 3, 1, 9, 0, tzinfo=UTC),
            "effective_from": datetime(2026, 3, 1, 8, 0, tzinfo=UTC),
            "load_dts": ts_load,
        },
        {
            "order_id": "ORD-1",
            "status": "FILLED",
            "updated_at": datetime(2026, 3, 1, 10, 0, tzinfo=UTC),
            "effective_from": datetime(2026, 3, 1, 9, 30, tzinfo=UTC),
            "load_dts": ts_load,
        },
    ]
    rep_eff = DuckDbProverAdapter().prove(
        ir_eff, [], source_rows_by_table={tbl_id: eff_rows}, table_sample_flags={tbl_id: True}
    )
    eff_hints = [
        c for c in rep_eff.counterexamples if c.get("rule_id") == "DV-DYN-004" and "remediation_hint" in c
    ]
    assert eff_hints
    assert eff_hints[0].get("candidate_applied_dts_col") == "effective_from"

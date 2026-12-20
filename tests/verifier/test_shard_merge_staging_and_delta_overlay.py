"""Behavioral tests for DraftStagingSpec/mounted merge and overlay_delta_onto_prior_ir."""

from __future__ import annotations

from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.ontology import ColumnExclusionSpec, GraphAOntology
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    DraftStagingSpec,
    DraftVaultIR,
    LateralUnnestSpec,
    StructuredExtractSpec,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    IRField,
    LinkParticipantSpec,
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    SourceBindingSpec,
)
from opendv.verifier._l1_shard_triage import _filter_shard_halos, merge_draft_shards
from opendv.verifier.l1_codemods import (
    overlay_delta_onto_prior_ir,
    promote_draft_to_certified,
    run_l1_codemods,
)


def _port(port_name: str, entity: str, project: str = "upstream-core") -> LogicalPortContractSpec:
    return LogicalPortContractSpec(
        port_view_name=port_name,
        upstream_project_id=project,
        upstream_wave_number=1,
        entity_name=entity,
        parent_hk_col="hk_party",
        exposed_fields=[
            IRField(field_id=1, name="hk_party", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False)
        ],
        contract_sha256="a" * 64,
    )


def _mount(
    entity: str, *, epoch: int = 1, sha: str = "a" * 64, project: str = "upstream-core"
) -> MountedEntityContractSpec:
    return MountedEntityContractSpec(
        upstream_project_id=project,
        upstream_wave_number=1,
        entity_name=entity,
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=epoch,
        contract_sha256=sha,
        logical_ports=[_port(f"vw_port_{entity.removeprefix('hub_')}", entity, project)],
    )


def test_merge_draft_shards_and_halo_filter_handle_staging_specs_and_mounts() -> None:
    """Halo filtering drops non-owned staging_specs while merge dedups staging and mounts."""
    stg_owned = DraftStagingSpec(
        source_id="src1",
        table_id="t_orders",
        lateral_unnests=[LateralUnnestSpec(source_col="items", unnest_alias="it")],
        structured_extracts=[
            StructuredExtractSpec(target_col="item_sku", source_ref="it", path_segments=("sku",))
        ],
    )
    stg_halo = DraftStagingSpec(
        source_id="src1",
        table_id="t_customers",
        structured_extracts=[
            StructuredExtractSpec(target_col="tier", source_ref="meta", path_segments=("tier",))
        ],
    )
    stg_owned_extra = DraftStagingSpec(
        source_id="src1",
        table_id="t_orders",
        lateral_unnests=[
            LateralUnnestSpec(source_col="items", unnest_alias="it"),
            LateralUnnestSpec(source_col="tags", unnest_alias="tg"),
        ],
        structured_extracts=[
            StructuredExtractSpec(target_col="tag_val", source_ref="tg", path_segments=("v",))
        ],
    )

    s1 = DraftShardIR(
        cluster_id="c1",
        staging_specs=[stg_owned, stg_halo],
        mounted_contracts=[_mount("hub_party", epoch=1, sha="1" * 64)],
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_orders",
                        col_name="order_id",
                        source_id="src1",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src1",
                        table_id="t_orders",
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
    )
    s2 = DraftShardIR(
        cluster_id="c2",
        staging_specs=[stg_owned_extra],
        mounted_contracts=[_mount("hub_party", epoch=2, sha="2" * 64)],
    )

    filtered = _filter_shard_halos(
        s1,
        cluster_tables_by_id={"c1": ["t_orders"]},
        boundary_neighbors_by_shard={"c1": ["t_customers"]},
    )
    assert [sp.table_id for sp in filtered.staging_specs] == ["t_orders"]
    assert len(filtered.mounted_contracts) == 1

    merged_12 = merge_draft_shards(
        [s1, s2],
        project_id="proj-a",
        ontology_version="1.0",
        wave_number=1,
        cluster_tables_by_id={"c1": ["t_orders"], "c2": ["t_orders"]},
        boundary_neighbors_by_shard={"c1": ["t_customers"]},
    )
    merged_21 = merge_draft_shards(
        [s2, s1],
        project_id="proj-a",
        ontology_version="1.0",
        wave_number=1,
        cluster_tables_by_id={"c1": ["t_orders"], "c2": ["t_orders"]},
        boundary_neighbors_by_shard={"c1": ["t_customers"]},
    )
    assert len(merged_12.staging_specs) == 1
    assert {u.unnest_alias for u in merged_12.staging_specs[0].lateral_unnests} == {"it", "tg"}
    assert {e.target_col for e in merged_12.staging_specs[0].structured_extracts} == {
        "item_sku",
        "tag_val",
    }
    assert len(merged_12.mounted_contracts) == 1
    assert merged_12.mounted_contracts[0].contract_epoch == 2
    assert merged_12.mounted_contracts == merged_21.mounted_contracts

    prof = SourceProfile(
        source_id="src1",
        schema_fingerprint="fp1",
        table_count=1,
        tables=[
            TableProfile(
                table_id="t_orders",
                table_name="orders",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="order_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=10,
                    ),
                    ColumnProfile(
                        col_name="items",
                        sql_type="VARCHAR",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                    ),
                    ColumnProfile(
                        col_name="tags",
                        sql_type="VARCHAR",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                    ),
                ],
            )
        ],
    )
    cert = promote_draft_to_certified(merged_12, profiles=[prof])
    assert len(cert.mounted_contracts) == 1
    assert [lp.port_view_name for lp in cert.logical_ports] == ["vw_port_party"]


def _build_prior_ir() -> CertifiedVaultIR:
    hints = PhysicalLayoutHints(iceberg_tags={"zone": "Z2"})
    return CertifiedVaultIR(
        project_id="proj-x",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_clean",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_clean",
                        col_name="clean_id",
                        source_id="s1",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="t_clean", col_mappings={"clean_id": "clean_id"}
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_clean", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="clean_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                physical_hints=hints,
            ),
            CertifiedHubSpec(
                hub_name="hub_shared",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_clean",
                        col_name="shared_id",
                        source_id="s1",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="t_clean", col_mappings={"shared_id": "shared_id"}
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_shared", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="shared_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                physical_hints=hints,
            ),
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_clean_pair",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_clean",
                        role_name="r1",
                        fk_col_name="hk_clean",
                        source_col_names=["clean_id"],
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="t_clean", col_mappings={"clean_id": "clean_id"}
                    )
                ],
                physical_hints=hints,
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_clean",
                sat_kind="STANDARD",
                parent_name="hub_clean",
                source_id="s1",
                source_table_id="t_clean",
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="t_clean", col_mappings={"label": "label"}
                    )
                ],
                attributes=[
                    DraftField(name="label", logical_type="UTF8_STRING", nullable=True, is_pii=False)
                ],
                physical_hints=hints,
            )
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_clean",
                object_kind="PIT",
                root_hub="hub_clean",
                target_satellites_or_links=["sat_clean"],
                grain_cols=["hk_clean", "snapshot_dts"],
            ),
            PitBridgeSpec(
                object_name="pit_shared",
                object_kind="PIT",
                root_hub="hub_shared",
                target_satellites_or_links=[],
                grain_cols=["hk_shared", "snapshot_dts"],
            ),
        ],
        business_rule_sats=[
            BusinessRuleSatSpec(
                sat_name="bv_sat_clean",
                parent_name="hub_clean",
                parent_hk_col="hk_clean",
                rule_id="R1",
                inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_clean", join_kind="ANCHOR")],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="flag",
                        logical_type="UTF8_STRING",
                        expr=ColRefExpr(source_alias="h", column_name="clean_id"),
                    )
                ],
            ),
            BusinessRuleSatSpec(
                sat_name="bv_sat_shared",
                parent_name="hub_shared",
                parent_hk_col="hk_shared",
                rule_id="R2",
                inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_shared", join_kind="ANCHOR")],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="flag",
                        logical_type="UTF8_STRING",
                        expr=ColRefExpr(source_alias="h", column_name="shared_id"),
                    )
                ],
            ),
            BusinessRuleSatSpec(
                sat_name="bv_sat_chain",
                parent_name="hub_clean",
                parent_hk_col="hk_clean",
                rule_id="R3",
                inputs=[
                    BusinessSatInputSpec(alias="h", entity_name="hub_clean", join_kind="ANCHOR"),
                    BusinessSatInputSpec(alias="s", entity_name="bv_sat_shared", join_kind="LEFT"),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="chain_flag",
                        logical_type="UTF8_STRING",
                        expr=ColRefExpr(source_alias="s", column_name="flag"),
                    )
                ],
            ),
        ],
        information_marts=[
            MartViewSpec(
                view_name="information_mart.vw_clean_current",
                zone_id="Z4",
                root_entity="hub_clean",
                joined_entities=["sat_clean"],
                select_exprs={"hk_clean": "hub_clean.hk_clean"},
            ),
            MartViewSpec(
                view_name="information_mart.vw_chain_mart",
                zone_id="Z4",
                root_entity="hub_clean",
                joined_entities=["bv_sat_chain"],
                select_exprs={"hk_clean": "hub_clean.hk_clean"},
            ),
        ],
        column_triage=[
            ColumnTriageEntry(table_id="t_clean", col_name="clean_id", disposition="MODELED"),
        ],
        mounted_contracts=[_mount("hub_party", epoch=1, sha="a" * 64)],
    )


def test_overlay_delta_carries_clean_entities_invalidates_z3_z4_and_preserves_hwm() -> None:
    """Delta overlay preserves clean Wave-1 state, merges shared Hub bindings, honors HWMs."""
    prior = _build_prior_ir()
    delta_draft = DraftVaultIR(
        project_id="proj-x",
        ontology_version="1.1",
        wave_number=2,
        hubs=[
            DraftHubSpec(
                hub_name="hub_shared",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_dirty",
                        col_name="shared_id",
                        source_id="s2",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="s2",
                        table_id="t_dirty",
                        col_mappings={"shared_id": "shared_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_dirty",
                sat_kind="STANDARD",
                parent_name="hub_shared",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="s2",
                        table_id="t_dirty",
                        col_mappings={"status": "status"},
                    )
                ],
                attributes=[
                    DraftField(name="status", logical_type="UTF8_STRING", nullable=True, is_pii=False)
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id="t_dirty", col_name="shared_id", disposition="MODELED"),
            ColumnTriageEntry(table_id="t_dirty", col_name="status", disposition="MODELED"),
        ],
    )
    locks = EvolutionLockSpec(
        wave_number=1,
        iceberg_high_water_marks={"hub_shared": 10, "sat_dirty": 50},
    )
    overlaid, plan = overlay_delta_onto_prior_ir(
        delta_draft,
        prior,
        dirty_table_ids=["t_dirty"],
        locks=locks,
    )

    assert isinstance(plan, DeltaSynthesisPlan)
    assert plan.full_rebuild is False
    assert plan.dirty_table_ids == ["t_dirty"]
    assert "hub_clean" in plan.carried_forward_entity_names
    assert "sat_clean" in plan.carried_forward_entity_names
    assert "pit_clean" in plan.carried_forward_entity_names
    assert "bv_sat_clean" in plan.carried_forward_entity_names
    assert "information_mart.vw_clean_current" in plan.carried_forward_entity_names

    # Transitive Z2 -> Z3 -> Z4 invalidation removes dependents of hub_shared.
    assert "pit_shared" in plan.invalidated_z3_names
    assert "bv_sat_shared" in plan.invalidated_z3_names
    assert "bv_sat_chain" in plan.invalidated_z3_names
    assert "information_mart.vw_chain_mart" in plan.invalidated_z3_names
    assert {pb.object_name for pb in overlaid.pit_bridges} == {"pit_clean"}
    assert {bv.sat_name for bv in overlaid.business_rule_sats} == {"bv_sat_clean"}
    assert {mv.view_name for mv in overlaid.information_marts} == {
        "information_mart.vw_clean_current",
        "information_mart.vw_shared_current",
    }

    # Shared Hub retains clean binding + gains dirty binding; new satellite honors HWM 50.
    shared = next(h for h in overlaid.hubs if h.hub_name == "hub_shared")
    assert {sb.table_id for sb in shared.source_bindings} == {"t_clean", "t_dirty"}
    dirty_sat = next(s for s in overlaid.satellites if s.sat_name == "sat_dirty")
    assert min(f.field_id for f in dirty_sat.columns) > 50
    assert {(e.table_id, e.col_name) for e in overlaid.column_triage} == {
        ("t_clean", "clean_id"),
        ("t_dirty", "shared_id"),
        ("t_dirty", "status"),
    }

    # Full rebuild drops prior clean entities cleanly.
    full_ir, full_plan = overlay_delta_onto_prior_ir(
        delta_draft, prior, dirty_table_ids=["t_dirty"], locks=locks, full_rebuild=True
    )
    assert full_plan.full_rebuild is True
    assert full_plan.carried_forward_entity_names == []
    assert {h.hub_name for h in full_ir.hubs} == {"hub_shared"}


def test_run_l1_codemods_dirty_slice_skips_clean_tables() -> None:
    """Passing dirty_table_ids restricts L1 triage injection to the dirty slice."""
    profiles = [
        SourceProfile(
            source_id="s1",
            schema_fingerprint="fp",
            table_count=2,
            tables=[
                TableProfile(
                    table_id="t_clean",
                    table_name="clean_tbl",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="clean_col",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                ),
                TableProfile(
                    table_id="t_dirty",
                    table_name="dirty_tbl",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="dirty_col",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                ),
            ],
        )
    ]
    draft = DraftVaultIR(project_id="p", ontology_version="1.0", wave_number=2)
    dl1, cir, _ = run_l1_codemods(draft, profiles=profiles, dirty_table_ids=["t_dirty"])
    assert {e.table_id for e in dl1.column_triage} == {"t_dirty"}
    assert [b.source_table_id for b in cir.bronze_tables] == ["t_dirty"]


def test_overlay_retains_clean_feeders_on_omitted_shared_entities_and_filters_exclusions() -> None:
    """Omitting a shared Hub from delta keeps clean bindings; exclusions stay scoped to dirty."""
    prior = _build_prior_ir()
    shared_hub = next(h for h in prior.hubs if h.hub_name == "hub_shared")
    shared_hub_multi = shared_hub.model_copy(
        update={
            "business_keys": [
                *shared_hub.business_keys,
                BusinessKeyPart(
                    table_id="t_dirty",
                    col_name="dirty_shared_id",
                    source_id="s2",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_value="GLOBAL",
                ),
            ],
            "source_bindings": [
                *shared_hub.source_bindings,
                SourceBindingSpec(
                    source_id="s2",
                    table_id="t_dirty",
                    col_mappings={"dirty_shared_id": "dirty_shared_id"},
                ),
            ],
        }
    )
    prior_multi = prior.model_copy(
        update={"hubs": [shared_hub_multi if h.hub_name == "hub_shared" else h for h in prior.hubs]}
    )
    # Delta omits hub_shared while marking t_dirty dirty.
    delta_empty = DraftVaultIR(project_id="proj-x", ontology_version="1.1", wave_number=2)
    overlaid, _plan = overlay_delta_onto_prior_ir(
        delta_empty, prior_multi, dirty_table_ids=["t_dirty"]
    )
    kept_shared = next(h for h in overlaid.hubs if h.hub_name == "hub_shared")
    assert {sb.table_id for sb in kept_shared.source_bindings} == {"t_clean"}
    assert [bk.table_id for bk in kept_shared.business_keys] == ["t_clean"]
    assert kept_shared.hash_recipe is not None
    assert kept_shared.hash_recipe.source_columns == ["shared_id"]

    # Clean-table ontology column_exclusions must not be injected during dirty-slice L1.
    profiles = [
        SourceProfile(
            source_id="s1",
            schema_fingerprint="fp",
            table_count=2,
            tables=[
                TableProfile(
                    table_id="t_clean",
                    table_name="clean_tbl",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="clean_id",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                ),
                TableProfile(
                    table_id="t_dirty",
                    table_name="dirty_tbl",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="dirty_col",
                            sql_type="VARCHAR",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                ),
            ],
        )
    ]
    ont = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="test_ns",
        column_exclusions=[
            ColumnExclusionSpec(
                source_id="s1",
                table_id="t_clean",
                col_name="clean_id",
                category="technical_surrogate",
                rationale="Surrogate key excluded only on clean table in Stage 2.",
            ),
            ColumnExclusionSpec(
                source_id="s1",
                table_id="t_dirty",
                col_name="dirty_col",
                category="technical_surrogate",
                rationale="Surrogate key excluded on dirty table in Stage 2.",
            ),
        ],
    )
    dl1, _cir, _ = run_l1_codemods(
        DraftVaultIR(project_id="p", ontology_version="1.0", wave_number=2),
        profiles=profiles,
        ontology=ont,
        dirty_table_ids=["t_dirty"],
    )
    assert {e.table_id for e in dl1.column_triage} == {"t_dirty"}
    assert dl1.column_triage[0].disposition == "SYSTEM_SURROGATE_DROPPED"


def test_stage3b_draft_mart_preserves_z3_zone_and_prior_sat_pii() -> None:
    """DraftMartViewSpec preserves Z3 zone_id and carried-forward satellite PII metadata."""
    from opendv.models.business_vault import DraftMartViewSpec
    from opendv.models.vault_ir import DraftHubSpec, DraftSourceBinding
    from opendv.verifier._l1_promote import promote_draft_to_certified

    prior_sat = CertifiedSatelliteSpec(
        sat_name="sat_cust_pii",
        sat_kind="PII",
        parent_name="hub_clean",
        source_id="s1",
        source_table_id="t_clean",
        columns=[
            IRField(
                field_id=1,
                name="hk_clean",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
                classification_tag="HASH_KEY",
            ),
            IRField(
                field_id=2,
                name="email_hash",
                logical_type="UTF8_STRING",
                nullable=False,
                is_pii=True,
                classification_tag="PII_EMAIL",
            ),
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    prior = CertifiedVaultIR(
        project_id="p",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_clean",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="t_clean",
                        col_name="clean_id",
                        source_id="s1",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="t_clean", col_mappings={"clean_id": "clean_id"}
                    )
                ],
                columns=[
                    IRField(
                        field_id=1,
                        name="hk_clean",
                        logical_type="FIXED_BINARY_32",
                        nullable=False,
                        is_pii=False,
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        ],
        satellites=[prior_sat],
    )
    z3_mart = DraftMartViewSpec(
        mart_name="business_vault.vw_cust_helper",
        zone_id="Z3",
        view_kind="ESAT_INTERVALS",
        root_entity="hub_clean",
        joined_entities=["sat_cust_pii"],
        select_exprs={"email_hash": "sat_cust_pii.email_hash"},
    )
    cert = promote_draft_to_certified(
        DraftVaultIR(
            project_id="p",
            ontology_version="1.0",
            wave_number=2,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_clean",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    source_bindings=[
                        DraftSourceBinding(
                            source_id="s1",
                            table_id="t_clean",
                            col_mappings={"clean_id": "clean_id"},
                        )
                    ],
                )
            ],
        ),
        prior_ir=prior,
        draft_marts=[z3_mart],
    )
    promoted = [m for m in cert.information_marts if m.view_name == "business_vault.vw_cust_helper"]
    assert len(promoted) == 1
    assert promoted[0].zone_id == "Z3"
    email_col = next(c for c in promoted[0].columns if c.name == "email_hash")
    assert email_col.is_pii is True
    assert email_col.classification_tag == "PII_EMAIL"
    assert email_col.nullable is False


def test_merge_shared_hub_preserves_higher_tier_and_concept_on_delta() -> None:
    """Shared Hub delta cannot downgrade key_tier or drop concept_uri/hk_col_name (EVO-01)."""
    from opendv.verifier._l1_overlay_helpers import merge_shared_hub

    prior_hub = CertifiedHubSpec(
        hub_name="hub_shared",
        concept_uri="urn:fibo:Party",
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                table_id="t_clean",
                col_name="shared_id",
                source_id="s1",
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="s1", table_id="t_clean", col_mappings={"shared_id": "shared_id"}
            )
        ],
        columns=[
            IRField(field_id=1, name="hk_shared", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="shared_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    delta_downgrade = prior_hub.model_copy(
        update={
            "concept_uri": None,
            "key_tier": "TIER_3_LOCAL_SCOPED",
            "columns": [
                IRField(field_id=1, name="hk_wrong", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                prior_hub.columns[1],
            ],
            "source_bindings": [
                SourceBindingSpec(
                    source_id="s2", table_id="t_dirty", col_mappings={"shared_id": "shared_id"}
                )
            ],
        }
    )
    merged = merge_shared_hub(prior_hub, delta_downgrade, {"t_dirty"}, {})
    assert merged.key_tier == "TIER_1_GLOBAL_STANDARD"
    assert merged.concept_uri == "urn:fibo:Party"
    assert merged.hk_col_name == "hk_shared"
    assert {sb.table_id for sb in merged.source_bindings} == {"t_clean", "t_dirty"}

    from opendv.models.vault_ir_certified import LoadSemanticsSpec

    dirty_prior = prior_hub.model_copy(
        update={"load_semantics": LoadSemanticsSpec(source_table_id="t_dirty", dedup_order_cols=["old_col"])}
    )
    fresh_ls = LoadSemanticsSpec(source_table_id="t_dirty", dedup_order_cols=["new_col"])
    merged_dirty_ls = merge_shared_hub(
        dirty_prior, delta_downgrade.model_copy(update={"load_semantics": fresh_ls}), {"t_dirty"}, {}
    )
    assert merged_dirty_ls.load_semantics is not None
    assert merged_dirty_ls.load_semantics.dedup_order_cols == ["new_col"]

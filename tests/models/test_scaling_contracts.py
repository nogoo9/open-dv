"""Behavioral tests for Phase-1A Layer-1 Merkle, Conformance, Budget, and Vault IR contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

import opendv.models as models_pkg
from opendv.models._vault_ir_z1_z3 import DraftStagingSpec, IRField, LateralUnnestSpec
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
)
from opendv.models.conformance import (
    CrosswalkBindingSpec,
    DomainOwnershipContractSpec,
    EnterpriseConformancePack,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
    PublishedDomainContract,
    WitnessVectorSpec,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    LEGACY_SQLITE_SCHEMA_RESET_REQUIRED,
    MOUNTED_EPOCH_SUPERSEDED,
    PAYLOAD_INLINE_LIMIT_EXCEEDED,
    PROBLEM_REASON_ERROR_CODES,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import LockedHubGrainSpec, LockedSatelliteSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.merkle import (
    CatalogDescriptionSlice,
    ColumnTriageSlice,
    ConceptTableBindingSlice,
    DeltaSynthesisPlan,
    EvolutionAliasSlice,
    EvolutionColumnSlice,
    EvolutionSatSlice,
    MerkleArtifactManifest,
    ScopedVaultSlice,
    TableOverlapSlice,
    VaultEntityPatch,
)
from opendv.models.ontology import ConceptTableBinding
from opendv.models.policy import CEGAR_POLICY_SPECS, HarnessBudget, scale_budget_by_dirty_columns
from opendv.models.project import TargetManifest
from opendv.models.project_spi import ArtifactKind, InputProvenance, WavePinOp
from opendv.models.vault_ir import ColumnTriageEntry, DraftShardIR, DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR, HashRecipeSpec


def _sample_hub_contract() -> EnterpriseHubContractSpec:
    return EnterpriseHubContractSpec(
        hub_name="hub_instrument",
        concept_uri="urn:opendv:am:Instrument",
        glossary_term=GlossaryTermSpec(
            label="Instrument",
            definition="Tradable financial instrument identified by ISIN.",
        ),
        contract_epoch=1,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("isin",),
            key_tier="TIER_1_GLOBAL_STANDARD",
        ),
        hash_recipe=HashRecipeSpec(
            target_col="hk_instrument",
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=["isin"],
            sort_alphabetically=True,
        ),
        witness_vectors=[
            WitnessVectorSpec(
                inputs={"isin": "US0378331005"},
                bkcc_literal="GLOBAL",
                expected_hk_hex="a" * 64,
            )
        ],
        exported_ports=[
            LogicalPortContractSpec(
                port_view_name="vw_port_equities_instrument",
                upstream_project_id="equities",
                upstream_wave_number=1,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[
                    IRField(
                        field_id=1,
                        name="ticker",
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    )
                ],
                contract_sha256="b" * 64,
            )
        ],
        owner_project_id="equities",
        target_schema_hint="core_vault",
    )


def test_merkle_and_conformance_d16_barrel_exclusion_and_strict_roundtrip() -> None:
    """Verify merkle/conformance DTOs stay excluded from __init__ and enforce extra='forbid'."""
    for hidden in (
        "MerkleArtifactManifest",
        "ScopedVaultSlice",
        "EnterpriseConformancePack",
        "WitnessVectorSpec",
        "MountedEntityContractSpec",
    ):
        assert hidden not in models_pkg.__all__
        assert not hasattr(models_pkg, hidden)

    manifest = MerkleArtifactManifest(
        artifact_kind=ArtifactKind.VAULT_IR,
        header={"project_id": "p1", "wave_number": 1},
        sorted_leaves={"hub": {"hub_instrument": "c" * 64}},
    )
    assert manifest.envelope_version == "merkle_v1"
    assert MerkleArtifactManifest.model_validate_json(manifest.model_dump_json()) == manifest

    slices = [
        ColumnTriageSlice(
            table_id="tbl_orders",
            entries=[
                ColumnTriageEntry(
                    table_id="tbl_orders",
                    col_name="order_id",
                    disposition="MODELED",
                    target_ref="hub_order",
                )
            ],
        ),
        ConceptTableBindingSlice(
            concept_id="urn:am:Order",
            bindings=[
                ConceptTableBinding(source_id="src1", table_id="tbl_orders", col_name="order_id")
            ],
        ),
        CatalogDescriptionSlice(
            table_id="tbl_orders", column_descriptions={"order_id": "Order identifier"}
        ),
        TableOverlapSlice(
            table_id="tbl_orders",
            overlaps=[
                PkContainmentOverlap(
                    left_source_id="src1",
                    left_table_id="tbl_orders",
                    left_col="acct_id",
                    right_source_id="src1",
                    right_table_id="tbl_accts",
                    right_col="acct_id",
                    overlap_ratio=1.0,
                    compared_hashes=10,
                )
            ],
        ),
        EvolutionColumnSlice(
            table_id="tbl_orders",
            locked_columns=["order_id"],
            locked_types={"order_id": "UTF8_STRING"},
            iceberg_high_water_marks={"hub_order": 3},
        ),
        EvolutionSatSlice(
            sat_name="sat_order_core",
            locked_sat_spec=LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_order",
                hash_diff_cols=("status",),
            ),
        ),
        EvolutionAliasSlice(alias_key="hub_order", physical_alias="hub_order"),
        ScopedVaultSlice(
            project_id="p1",
            revision_id="rev-1",
            entity_keys_by_kind={"hub": ["hub_order"]},
            entities={"hub": {"hub_order": {"hub_name": "hub_order"}}},
            manifest_sha256="d" * 64,
        ),
        VaultEntityPatch(
            entity_kind="hub",
            entity_key="hub_order",
            operation="UPSERT",
            payload={"hub_name": "hub_order"},
        ),
        DeltaSynthesisPlan(dirty_table_ids=["tbl_orders"], full_rebuild=False),
    ]
    for item in slices:
        dumped = item.model_dump(mode="json")
        assert type(item).model_validate(dumped) == item
        with pytest.raises(ValidationError):
            type(item).model_validate({**dumped, "unexpected_extra": 1})


def test_witness_vector_spec_rejects_pii_and_redacted_placeholders_fail_closed() -> None:
    """WitnessVectorSpec allows synthetic digests but rejects PII and placeholders."""
    clean = WitnessVectorSpec(
        inputs={"account_code": "ACCT-0001"},
        bkcc_literal="CORP",
        expected_hk_hex="f" * 64,
    )
    assert clean.expected_hk_hex == "f" * 64

    bad_cases: list[dict[str, object]] = [
        {"inputs": {"tax_id": "123-45-6789"}, "expected_hk_hex": "a" * 64},
        {"inputs": {"contact": "alice@example.com"}, "expected_hk_hex": "a" * 64},
        {"inputs": {"acct": "<MASKED_PII>"}, "expected_hk_hex": "a" * 64},
        {"inputs": {"acct": "[REDACTED_EMAIL]"}, "expected_hk_hex": "a" * 64},
        {"inputs": {"[REDACTED_COL]": "SYNTH-1"}, "expected_hk_hex": "a" * 64},
        {
            "inputs": {"acct": "SYNTH-1"},
            "bkcc_literal": "ops@example.com",
            "expected_hk_hex": "a" * 64,
        },
        {
            "inputs": {"acct": "SYNTH-1"},
            "bkcc_literal": "[REDACTED_BKCC]",
            "expected_hk_hex": "a" * 64,
        },
        {"inputs": {"acct": "SYNTH-1"}, "expected_hk_hex": "<MASKED_PII>"},
    ]
    for kwargs in bad_cases:
        with pytest.raises(OpenDVError) as exc_info:
            WitnessVectorSpec(**kwargs)  # type: ignore[arg-type]
        assert exc_info.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert exc_info.value.context == {
            "reason": CONFORMANCE_CONTRACT_VIOLATION,
            "field": "witness_vectors",
        }


def test_conformance_dtos_and_closed_error_reason_mappings() -> None:
    """Conformance pack DTOs enforce StrictModel and ErrorCode stays closed at 36."""
    assert len(ErrorCode) == 36
    assert PROBLEM_REASON_ERROR_CODES == {
        CONFORMANCE_CONTRACT_VIOLATION: ErrorCode.VERIFICATION_GATE_FAILED,
        MOUNTED_EPOCH_SUPERSEDED: ErrorCode.REVISION_CONFLICT,
        LEGACY_SQLITE_SCHEMA_RESET_REQUIRED: ErrorCode.INTERNAL_SERVER_ERROR,
        PAYLOAD_INLINE_LIMIT_EXCEEDED: ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
    }

    hub_contract = _sample_hub_contract()
    pack = EnterpriseConformancePack(
        git_commit_sha="e" * 40,
        hubs=[hub_contract],
        crosswalks=[
            EnterpriseCrosswalkContractSpec(
                sal_name="sal_instrument",
                left_hub="hub_instrument",
                right_hub="hub_fi_bond",
                contract_epoch=1,
                crosswalk_bindings=[
                    CrosswalkBindingSpec(
                        source_entity="vw_port_equities_instrument",
                        left_key_cols=["isin"],
                        right_key_cols=["bond_isin"],
                        lookup_ref_table="ref_isin_map",
                    )
                ],
            )
        ],
        domains=[
            DomainOwnershipContractSpec(
                project_id="equities",
                owned_tables=["tbl_eq_trades"],
                owned_hubs=["hub_instrument"],
                contract_epoch=1,
            )
        ],
    )
    published = PublishedDomainContract(
        project_id="equities",
        wave_number=1,
        contract_epoch=1,
        hub_contracts=[hub_contract],
        logical_ports=hub_contract.exported_ports,
        contract_sha256="1" * 64,
    )
    mount = MountedEntityContractSpec(
        upstream_project_id="equities",
        upstream_wave_number=1,
        entity_name="hub_instrument",
        mount_role="HUB_FEEDER",
        contract_epoch=1,
        contract_sha256="2" * 64,
        hub_contract=hub_contract,
        logical_ports=hub_contract.exported_ports,
    )

    for dto in (pack, published, mount):
        raw = dto.model_dump(mode="json")
        assert type(dto).model_validate(raw) == dto
        with pytest.raises(ValidationError):
            type(dto).model_validate({**raw, "extra_key": True})


def test_scale_budget_by_dirty_columns_math_caps_and_pool_conservation() -> None:
    """scale_budget_by_dirty_columns enforces exact scaling, caps, and 55/25/20 pool sum."""
    base = CEGAR_POLICY_SPECS["balanced"].budget
    assert base.synthesis_pool_tokens is None

    scaled_zero = scale_budget_by_dirty_columns(base, 0)
    assert scaled_zero.max_turns == base.max_turns + 4
    assert scaled_zero.max_tokens == base.max_tokens
    assert scaled_zero.timeout_seconds == base.timeout_seconds
    assert scaled_zero.synthesis_pool_tokens == (scaled_zero.max_tokens * 55) // 100
    assert scaled_zero.repair_pool_tokens == (scaled_zero.max_tokens * 25) // 100
    assert (
        scaled_zero.synthesis_pool_tokens
        + scaled_zero.repair_pool_tokens
        + scaled_zero.critic_pool_tokens
        == scaled_zero.max_tokens
    )

    # 301 columns -> scale = ceil(301/150) = 3
    small_base = HarnessBudget(max_turns=10, max_tokens=10_000, timeout_seconds=60)
    scaled_301 = scale_budget_by_dirty_columns(small_base, 301)
    assert scaled_301.max_turns == 22
    assert scaled_301.max_tokens == 90_000
    assert scaled_301.timeout_seconds == 360
    assert scaled_301.synthesis_pool_tokens == 49_500
    assert scaled_301.repair_pool_tokens == 22_500
    assert scaled_301.critic_pool_tokens == 18_000

    # Extreme scale hits caps cleanly while conserving pool tokens
    capped = scale_budget_by_dirty_columns(small_base, 1_000_000_000)
    assert capped.max_turns == 50_000
    assert capped.max_tokens == 100_000_000
    assert capped.timeout_seconds == 86_400
    assert (
        capped.synthesis_pool_tokens + capped.repair_pool_tokens + capped.critic_pool_tokens
        == capped.max_tokens
    )

    with pytest.raises(ValueError, match="non-negative"):
        scale_budget_by_dirty_columns(base, -1)


def test_business_vault_widened_prefixes_and_ir_mount_extensions() -> None:
    """BusinessRuleSatSpec accepts sal_/hal_/t_lnk_/vw_port_ and DraftShardIR carries staging."""
    for parent_name, expected_hk in (
        ("sal_instrument", "hk_sal_instrument"),
        ("hal_org_tree", "hk_hal_org_tree"),
        ("t_lnk_trade_exec", "hk_trade_exec"),
    ):
        inputs = [
            BusinessSatInputSpec(alias="p", entity_name=parent_name, join_kind="ANCHOR"),
            BusinessSatInputSpec(
                alias="port",
                entity_name="vw_port_equities_instrument",
                join_kind="LEFT",
                join_on_hk_col="hk_instrument",
            ),
            BusinessSatInputSpec(
                alias="ref",
                entity_name="ref_currency",
                join_kind="LEFT",
                join_on_hk_col="hk_currency",
            ),
        ]
        computed = [
            BusinessComputedFieldSpec(
                name="norm_code",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="port", column_name="ticker"),
            )
        ]
        draft_sat = DraftBusinessRuleSatSpec(
            sat_name="bv_sat_test_rule",
            parent_name=parent_name,
            rule_id="R-1",
            inputs=inputs,
            computed_fields=computed,
        )
        cert_sat = BusinessRuleSatSpec(
            sat_name="bv_sat_test_rule",
            parent_name=parent_name,
            parent_hk_col=expected_hk,
            rule_id="R-1",
            inputs=inputs,
            computed_fields=computed,
        )
        assert cert_sat.parent_hk_col == expected_hk
        assert draft_sat.parent_name == parent_name

    with pytest.raises(ValidationError):
        BusinessSatInputSpec(alias="bad", entity_name="unknown_tbl")

    mount = MountedEntityContractSpec(
        upstream_project_id="equities",
        upstream_wave_number=1,
        entity_name="hub_instrument",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="3" * 64,
    )
    staging = DraftStagingSpec(
        source_id="src1",
        table_id="tbl_events",
        lateral_unnests=[LateralUnnestSpec(source_col="payload_arr", unnest_alias="elem")],
    )
    shard = DraftShardIR(cluster_id="c_00001", staging_specs=[staging], mounted_contracts=[mount])
    assert len(shard.staging_specs) == 1
    assert shard.mounted_contracts[0].mount_role == "EXTERNAL_READ_ONLY"
    with pytest.raises(ValidationError):
        DraftShardIR(cluster_id="c1", bridges=[])  # type: ignore[call-arg]

    draft_vault = DraftVaultIR(
        project_id="risk_bv", ontology_version="1.0", wave_number=1, mounted_contracts=[mount]
    )
    cert_vault = CertifiedVaultIR(
        project_id="risk_bv",
        ontology_version="1.0",
        wave_number=1,
        mounted_contracts=[mount],
        logical_ports=_sample_hub_contract().exported_ports,
    )
    assert len(draft_vault.mounted_contracts) == 1
    assert len(cert_vault.logical_ports) == 1

    tm = TargetManifest(
        target_id="dbt",
        last_compiled_wave=1,
        verification_tier="RUNTIME_VERIFIED",
        certification_status="CERTIFIED",
        proof_scope="DELTA_SUBGRAPH",
        proved_entity_count=12,
        stubbed_boundary_hub_count=2,
        carried_forward_entity_count=100,
        estate_sql_pack_sha256="4" * 64,
        conformance_registry_sha256="5" * 64,
        mounted_contract_digests={"equities:hub_instrument": "3" * 64},
    )
    assert tm.proof_scope == "DELTA_SUBGRAPH"
    assert WavePinOp(wave_id="w1", revision_id="r1", role="conformance_snapshot").role == (
        "conformance_snapshot"
    )
    assert WavePinOp(wave_id="w1", revision_id="r2", role="mounted_contract").role == (
        "mounted_contract"
    )
    prov = InputProvenance(
        preferences_sha256="6" * 64,
        settings_modeling_sha256="7" * 64,
        conformance_registry_sha256="5" * 64,
        mounted_contract_digests={"equities:hub_instrument": "3" * 64},
    )
    assert prov.conformance_registry_sha256 == "5" * 64

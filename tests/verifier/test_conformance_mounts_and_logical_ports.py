"""End-to-end conformance verifier, WitnessVector, TIER_3->sal_*, and vw_port_* tests (WP-1C.7)."""

from __future__ import annotations

from typing import Any

import pytest

from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
    WitnessVectorSpec,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import EvolutionLockSpec, LockedHubGrainSpec, LockedSatelliteSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.ir_kernel import ZERO_KEY_UNKNOWN, execute_hash_recipe
from opendv.models.vault_ir import BusinessKeyPart, DecimalType, LinkParticipantSpec
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LinkParticipantHashSpec,
    PhysicalLayoutHints,
    SourceBindingSpec,
)
from opendv.service.workflows._conformance_registry_svc import diff_conformance_contracts
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.verifier._v25_conf_rules import raise_for_conformance_diagnostics
from opendv.verifier.ports import VerifierContext
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates

_URI_INST = "https://spec.edmcouncil.org/fibo/ontology/SEC/Instrument"
_HINTS = PhysicalLayoutHints()


def _f(fid: int, name: str, ltype: Any, *, nullable: bool = False) -> IRField:
    return IRField(field_id=fid, name=name, logical_type=ltype, nullable=nullable, is_pii=False)


def _recipe(
    cols: list[str] | None = None,
    *,
    target_col: str = "hk_instrument",
    bkcc: str | None = "GLOBAL",
) -> HashRecipeSpec:
    keys = cols or ["isin", "mic"]
    return HashRecipeSpec(
        target_col=target_col,
        recipe_kind="HUB_HK",
        bkcc_literal=bkcc,
        source_columns=keys,
        key_columns=keys,
        sort_alphabetically=False,
    )


def _witness(
    inputs: dict[str, str],
    recipe: HashRecipeSpec,
    *,
    key_tier: Any = "TIER_1_GLOBAL_STANDARD",
    bkcc: str | None = None,
) -> WitnessVectorSpec:
    eff = recipe.model_copy(update={"bkcc_literal": bkcc}) if bkcc else recipe
    hk = execute_hash_recipe(eff, inputs, key_tier=key_tier)
    return WitnessVectorSpec(inputs=inputs, bkcc_literal=bkcc, expected_hk_hex=hk)


def _port(
    fields: list[IRField],
    *,
    wave: int = 1,
    view_name: str = "vw_port_equities_instrument",
) -> LogicalPortContractSpec:
    return LogicalPortContractSpec(
        port_view_name=view_name,
        upstream_project_id="equities",
        upstream_wave_number=wave,
        entity_name="hub_instrument",
        parent_hk_col="hk_instrument",
        exposed_fields=fields,
        contract_sha256="a" * 64,
    )


def _hub_contract(
    *,
    epoch: int = 1,
    bk_tuple: tuple[str, ...] = ("isin", "mic"),
    bkcc: str = "GLOBAL",
    ports: list[LogicalPortContractSpec] | None = None,
    vectors: list[WitnessVectorSpec] | None = None,
) -> EnterpriseHubContractSpec:
    rec = _recipe(list(bk_tuple), bkcc=bkcc)
    return EnterpriseHubContractSpec(
        hub_name="hub_instrument",
        concept_uri=_URI_INST,
        glossary_term=GlossaryTermSpec(
            label="Instrument",
            definition="Canonical enterprise financial instrument.",
        ),
        contract_epoch=epoch,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=bk_tuple,
            key_tier="TIER_1_GLOBAL_STANDARD",
            bk_types={c: "UTF8_STRING" for c in bk_tuple},
        ),
        hash_recipe=rec,
        witness_vectors=vectors or [],
        exported_ports=ports or [],
        owner_project_id="equities",
        target_schema_hint="core_eq",
        status="ACTIVE",
    )


def _mount(
    hc: EnterpriseHubContractSpec,
    *,
    epoch: int = 1,
    role: Any = "EXTERNAL_READ_ONLY",
    ports: list[LogicalPortContractSpec] | None = None,
    entity_name: str | None = None,
) -> MountedEntityContractSpec:
    return MountedEntityContractSpec(
        upstream_project_id="equities",
        upstream_wave_number=epoch,
        entity_name=entity_name or hc.hub_name,
        mount_role=role,
        contract_epoch=epoch,
        contract_sha256="b" * 64,
        hub_contract=hc,
        logical_ports=ports or list(hc.exported_ports),
    )


def _local_hub(
    hub_name: str = "hub_instrument",
    *,
    concept_uri: str = _URI_INST,
    key_tier: Any = "TIER_1_GLOBAL_STANDARD",
    bk_cols: tuple[str, ...] = ("isin", "mic"),
    bkcc: str = "GLOBAL",
) -> CertifiedHubSpec:
    hk = f"hk_{hub_name.removeprefix('hub_')}"
    return CertifiedHubSpec(
        hub_name=hub_name,
        concept_uri=concept_uri,
        key_tier=key_tier,
        business_keys=[
            BusinessKeyPart(
                source_id="src1",
                table_id="src1:inst",
                col_name=c,
                canonical_col_name=c,
                key_tier=key_tier,
                bkcc_value=bkcc,
            )
            for c in bk_cols
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src1",
                table_id="src1:inst",
                col_mappings={c: c for c in bk_cols},
                key_tier=key_tier,
            )
        ],
        columns=[
            _f(1, hk, "FIXED_BINARY_32"),
            _f(2, "load_dts", "TIMESTAMP_UTC_US"),
            _f(3, "rec_src", "UTF8_STRING"),
            *(_f(4 + i, c, "UTF8_STRING") for i, c in enumerate(bk_cols)),
        ],
        hash_recipe=_recipe(list(bk_cols), target_col=hk, bkcc=bkcc),
        physical_hints=_HINTS,
    )


def test_witness_vectors_cross_domain_z1_parity_and_pii_rejection() -> None:
    """Prove deterministic Z1 HK matching across domains and fail-closed PII/digest rejection."""
    up_recipe = _recipe(["isin", "mic"], bkcc="GLOBAL")
    vecs = [
        _witness({"isin": "US0378331005", "mic": "XNAS"}, up_recipe),
        _witness({"isin": "GB0002374006", "mic": "XLON"}, up_recipe),
        WitnessVectorSpec(inputs={"isin": "", "mic": ""}, expected_hk_hex=ZERO_KEY_UNKNOWN),
    ]
    hc = _hub_contract(vectors=vecs)
    mount = _mount(hc, role="HUB_FEEDER")

    downstream_hub = _local_hub("hub_instrument", bk_cols=("isin", "mic"), bkcc="GLOBAL")
    downstream_lnk = CertifiedLinkSpec(
        link_name="lnk_risk_inst",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="inst",
                fk_col_name="hk_instrument",
                source_col_names=["sec_isin", "sec_mic"],
            )
        ],
        columns=[
            _f(1, "hk_risk_inst", "FIXED_BINARY_32"),
            _f(2, "hk_instrument", "FIXED_BINARY_32"),
            _f(3, "load_dts", "TIMESTAMP_UTC_US"),
            _f(4, "rec_src", "UTF8_STRING"),
        ],
        hash_recipe=HashRecipeSpec(
            target_col="hk_risk_inst",
            recipe_kind="LINK_HK",
            source_columns=["sec_isin", "sec_mic"],
            sort_alphabetically=False,
            participant_specs=[
                LinkParticipantHashSpec(
                    hub_name="hub_instrument",
                    role_name="inst",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_literal="GLOBAL",
                    source_columns=["sec_isin", "sec_mic"],
                )
            ],
        ),
        physical_hints=_HINTS,
    )
    downstream_sat = CertifiedSatelliteSpec(
        sat_name="sat_risk_inst",
        sat_kind="STANDARD",
        parent_name="hub_instrument",
        source_id="src1",
        source_table_id="src1:inst",
        columns=[
            _f(1, "hk_instrument", "FIXED_BINARY_32"),
            _f(2, "load_dts", "TIMESTAMP_UTC_US"),
            _f(3, "rec_src", "UTF8_STRING"),
            _f(4, "hash_diff", "FIXED_BINARY_32"),
        ],
        physical_hints=_HINTS,
    )
    ir_ok = CertifiedVaultIR(
        project_id="assetrisk_bv",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[downstream_hub],
        satellites=[downstream_sat],
        links=[downstream_lnk],
        mounted_contracts=[mount],
    )
    prover = DuckDbProverAdapter()
    rep_ok = prover.prove(ir_ok, [], real_row_proving=False)
    assert rep_ok.dyn_results["DV-DYN-006"] is True
    assert rep_ok.dyn_results["DV-DYN-007"] is True

    # Cross-domain key-order or BKCC drift fails DV-DYN-006 / DV-DYN-007 deterministically.
    bad_hub = _local_hub("hub_instrument", bk_cols=("mic", "isin"), bkcc="FI")
    rep_bad = prover.prove(
        ir_ok.model_copy(update={"hubs": [bad_hub], "links": []}),
        [],
        real_row_proving=False,
    )
    assert rep_bad.dyn_results["DV-DYN-006"] is False
    assert any(c.get("issue") == "witness_vector_hk_mismatch" for c in rep_bad.counterexamples)

    # Model validator rejects PII/placeholder/digest witness inputs with VERIFICATION_GATE_FAILED.
    for bad_inputs in (
        {"email": "alice@corp.example"},
        {"tax_id": "123-45-6789"},
        {"isin": "<MASKED_PII>"},
        {"hk_leak": "a" * 64},
    ):
        with pytest.raises(OpenDVError) as exc_val:
            WitnessVectorSpec(inputs=bad_inputs, expected_hk_hex="a" * 64)
        assert exc_val.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_val.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

    # Bypassing Pydantic via model_construct (PII or non-64-hex digest) still fails closed in prover.
    for bad_inputs, bad_hex in (
        ({"email": "alice@corp.example"}, "a" * 64),
        ({"isin": "US0378331005"}, "bad-hex"),
    ):
        bypassed = WitnessVectorSpec.model_construct(
            inputs=bad_inputs, bkcc_literal=None, expected_hk_hex=bad_hex
        )
        hc_bad = hc.model_copy(update={"witness_vectors": [bypassed]})
        with pytest.raises(OpenDVError) as exc_pii:
            prover.prove(
                ir_ok.model_copy(update={"mounted_contracts": [_mount(hc_bad)]}),
                [],
                real_row_proving=False,
            )
        assert exc_pii.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_pii.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION


def test_tier3_local_scoped_sal_crosswalk_reconciliation() -> None:
    """Unmerged shared-URI Hub requires TIER_3_LOCAL_SCOPED and reconciles via sal_*."""
    hc = _hub_contract()
    pack = EnterpriseConformancePack(hubs=[hc])
    mount_inst = _mount(hc)

    # Claiming TIER_2_ENTERPRISE_SOR on an unmerged Hub sharing _URI_INST triggers DV-CONF-002.
    bad_local = _local_hub(
        "hub_fixedincome_bond",
        key_tier="TIER_2_ENTERPRISE_SOR",
        bk_cols=("bond_id",),
        bkcc="FI",
    )
    rep_bad = run_v1_to_v6_gates(
        CertifiedVaultIR(
            project_id="fixed_income",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[bad_local],
            mounted_contracts=[mount_inst],
        ),
        VerifierContext(conformance_pack=pack),
        include_v6b=False,
    )
    c2 = [d for d in rep_bad.all_diagnostics if d.rule_id == "DV-CONF-002"]
    assert len(c2) == 1
    with pytest.raises(OpenDVError) as exc_c2:
        raise_for_conformance_diagnostics(c2)
    assert exc_c2.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert (exc_c2.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

    # Quarantining under TIER_3_LOCAL_SCOPED + sal_instrument_bond reconciles cleanly.
    ok_local = _local_hub(
        "hub_fixedincome_bond",
        key_tier="TIER_3_LOCAL_SCOPED",
        bk_cols=("bond_id",),
        bkcc="FI",
    )
    sal = CertifiedLinkSpec(
        link_name="sal_instrument_bond",
        link_kind="SAME_AS",
        zone_id="Z3",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="enterprise_inst",
                fk_col_name="hk_instrument",
                source_col_names=["isin", "mic"],
            ),
            LinkParticipantSpec(
                hub_name="hub_fixedincome_bond",
                role_name="local_bond",
                fk_col_name="hk_fixedincome_bond",
                source_col_names=["bond_id"],
            ),
        ],
        columns=[
            _f(1, "hk_sal_instrument_bond", "FIXED_BINARY_32"),
            _f(2, "hk_instrument", "FIXED_BINARY_32"),
            _f(3, "hk_fixedincome_bond", "FIXED_BINARY_32"),
            _f(4, "load_dts", "TIMESTAMP_UTC_US"),
            _f(5, "rec_src", "UTF8_STRING"),
        ],
        physical_hints=_HINTS,
    )
    rep_ok = run_v1_to_v6_gates(
        CertifiedVaultIR(
            project_id="fixed_income",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[ok_local],
            links=[sal],
            mounted_contracts=[mount_inst],
        ),
        VerifierContext(conformance_pack=pack),
        include_v6b=False,
    )
    conf_or_str = [
        d for d in rep_ok.all_diagnostics if d.rule_id.startswith(("DV-CONF-", "DV-STR-"))
    ]
    assert conf_or_str == []


def test_dv_conf_001_to_004_end_to_end_rejections() -> None:
    """Verify DV-CONF-001..004 gate diagnostics map to closed ErrorCode responses."""
    port = _port([_f(1, "ticker", "UTF8_STRING", nullable=True)])
    hc1 = _hub_contract(epoch=1, ports=[port])
    pack = EnterpriseConformancePack(hubs=[hc1])

    # DV-CONF-001: Hub grain order mismatch.
    rep1 = run_v1_to_v6_gates(
        CertifiedVaultIR(
            project_id="eq",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[_local_hub("hub_instrument", bk_cols=("mic", "isin"), bkcc="EQ")],
        ),
        VerifierContext(conformance_pack=pack),
        include_v6b=False,
    )
    d1 = [d for d in rep1.all_diagnostics if d.rule_id == "DV-CONF-001"]
    assert d1
    with pytest.raises(OpenDVError) as e1:
        raise_for_conformance_diagnostics(d1)
    assert e1.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert (e1.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

    # DV-CONF-003: Direct cross-project raw sat_* reference in BusinessRuleSatSpec.
    rep3 = run_v1_to_v6_gates(
        CertifiedVaultIR(
            project_id="risk",
            ontology_version="1.0.0",
            wave_number=1,
            mounted_contracts=[_mount(hc1)],
            business_rule_sats=[
                BusinessRuleSatSpec(
                    sat_name="bv_sat_bad_ref",
                    parent_name="hub_instrument",
                    parent_hk_col="hk_instrument",
                    rule_id="R1",
                    inputs=[
                        BusinessSatInputSpec(
                            alias="h", entity_name="hub_instrument", join_kind="ANCHOR"
                        ),
                        BusinessSatInputSpec(
                            alias="s", entity_name="sat_eq_instrument", join_kind="LEFT"
                        ),
                    ],
                    computed_fields=[
                        BusinessComputedFieldSpec(
                            name="ticker_copy",
                            logical_type="UTF8_STRING",
                            expr=ColRefExpr(source_alias="s", column_name="ticker"),
                        )
                    ],
                )
            ],
        ),
        VerifierContext(conformance_pack=pack),
        include_v6b=False,
    )
    d3 = [d for d in rep3.all_diagnostics if d.rule_id == "DV-CONF-003"]
    assert d3
    with pytest.raises(OpenDVError) as e3:
        raise_for_conformance_diagnostics(d3)
    assert e3.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert (e3.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION


def test_additive_vw_port_stability_vs_breaking_removal_and_type_narrowing() -> None:
    """Additive sat_*_ext_v2 widening preserves vw_port_*; removals/narrowing fail closed (409)."""
    p_w1 = _port(
        [
            _f(1, "ticker", "UTF8_STRING", nullable=True),
            _f(2, "price", DecimalType(precision=10, scale=2), nullable=True),
            _f(3, "lot_size", "INT32", nullable=True),
        ],
        wave=1,
    )
    hc_w1 = _hub_contract(epoch=1, ports=[p_w1])
    ir_w1 = CertifiedVaultIR(
        project_id="assetrisk_bv",
        ontology_version="1.0.0",
        wave_number=1,
        mounted_contracts=[_mount(hc_w1, epoch=1, ports=[p_w1])],
    )

    # Wave 2: additive new column + lossless widenings (Decimal(10,2)->Decimal(18,4), INT32->INT64).
    p_w2 = _port(
        [
            _f(1, "ticker", "UTF8_STRING", nullable=True),
            _f(2, "price", DecimalType(precision=18, scale=4), nullable=True),
            _f(3, "lot_size", "INT64", nullable=True),
            _f(4, "sector", "UTF8_STRING", nullable=True),
        ],
        wave=2,
    )
    hc_w2 = _hub_contract(epoch=2, ports=[p_w2])
    locks_w2 = EvolutionLockSpec(
        wave_number=2,
        locked_sat_specs={
            "sat_eq_instrument": LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_instrument",
                attr_types={"ticker": "UTF8_STRING", "price": DecimalType(precision=10, scale=2)},
            ),
            "sat_eq_instrument_ext_v2": LockedSatelliteSpec(
                sat_kind="EXT",
                parent_name="hub_instrument",
                extends_sat_name="sat_eq_instrument",
                companion_epoch=2,
                attr_types={
                    "price": DecimalType(precision=18, scale=4),
                    "lot_size": "INT64",
                    "sector": "UTF8_STRING",
                },
            ),
        },
    )
    ir_w2 = CertifiedVaultIR(
        project_id="assetrisk_bv",
        ontology_version="1.0.0",
        wave_number=2,
        mounted_contracts=[_mount(hc_w2, epoch=2, ports=[p_w2])],
    )
    rep_add = run_v1_to_v6_gates(
        ir_w2,
        VerifierContext(
            prior_certified_ir=ir_w1,
            evolution_locks=locks_w2,
            conformance_pack=EnterpriseConformancePack(hubs=[hc_w2]),
        ),
        include_v6b=False,
    )
    assert not [d for d in rep_add.all_diagnostics if d.rule_id == "DV-CONF-004"]
    assert diff_conformance_contracts(hc_w1, hc_w2)["is_breaking"] is False

    # Wave 3 breaking: port removes 'sector' and narrows Decimal(18,4)->Decimal(10,2) + INT64->INT32.
    p_w3_narrow = _port(
        [
            _f(1, "ticker", "UTF8_STRING", nullable=True),
            _f(2, "price", DecimalType(precision=10, scale=2), nullable=True),
            _f(3, "lot_size", "INT32", nullable=True),
        ],
        wave=3,
    )
    hc_w3_narrow = _hub_contract(epoch=3, ports=[p_w3_narrow])
    assert diff_conformance_contracts(hc_w2, hc_w3_narrow)["is_breaking"] is True
    rep_brk = run_v1_to_v6_gates(
        CertifiedVaultIR(
            project_id="assetrisk_bv",
            ontology_version="1.0.0",
            wave_number=3,
            mounted_contracts=[_mount(hc_w3_narrow, epoch=3, ports=[p_w3_narrow])],
        ),
        VerifierContext(
            prior_certified_ir=ir_w2,
            conformance_pack=EnterpriseConformancePack(hubs=[hc_w3_narrow]),
        ),
        include_v6b=False,
    )
    c4_brk = [d for d in rep_brk.all_diagnostics if d.rule_id == "DV-CONF-004"]
    assert len(c4_brk) >= 3
    with pytest.raises(OpenDVError) as exc_409:
        raise_for_conformance_diagnostics(c4_brk)
    assert exc_409.value.error_code == ErrorCode.REVISION_CONFLICT
    assert exc_409.value.http_status == 409
    assert (exc_409.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

    # Breaking port removal (no exported ports) also triggers 409 REVISION_CONFLICT.
    hc_w3_drop = _hub_contract(epoch=3, ports=[])
    rep_drop = run_v1_to_v6_gates(
        ir_w2,
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_w3_drop])),
        include_v6b=False,
    )
    c4_drop = [d for d in rep_drop.all_diagnostics if d.rule_id == "DV-CONF-004"]
    assert c4_drop
    with pytest.raises(OpenDVError) as exc_drop:
        raise_for_conformance_diagnostics(c4_drop)
    assert exc_drop.value.error_code == ErrorCode.REVISION_CONFLICT
    assert (exc_drop.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

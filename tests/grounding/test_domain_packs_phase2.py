"""Mock-free TDD suite for Slice 2.1: Pluggable DomainPack Registry & De-Financing Shared Layers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

import opendv.models as root_models
from opendv.grounding.structured._stage1_recall import is_fk_column
from opendv.grounding.structured.profiler import compute_column_shape_stats
from opendv.grounding.structured.steward_context import (
    detect_paired_columns,
    profile_column_evidence,
)
from opendv.grounding.structured.validators import (
    PATTERN_VALIDATORS,
    STRUCTURAL_PATTERN_KEYS,
    compute_structural_patterns,
)
from opendv.modeling._prompt_helpers import scan_fragility_surface
from opendv.models.domain_packs import (
    BUILTIN_DOMAIN_PACK_IDS,
    AcronymContextGuardSpec,
    DomainPackSpec,
    DomainValidatorSpec,
    PairedColumnRuleSpec,
    get_domain_pack,
    has_foreign_role_prefix,
    list_domain_packs,
    register_domain_pack,
    unregister_domain_pack,
)
from opendv.models.grounding import ColumnEvidence, ColumnPair, SemanticContext, TableEvidence
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftHubSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedVaultIR,
    PhysicalLayoutHints,
    SourceBindingSpec,
)
from opendv.service.workflows._grounding_reranker_helpers import (
    is_foreign_fk_column,
    resolve_key_authority,
)
from opendv.verifier._l1_alg_a2 import apply_alg_a2_ref_demotion
from opendv.verifier._l1_rules_alg import apply_alg_a4_bkcc_and_sparse_fks
from opendv.verifier._v6b_vault_ap import lint_vault_antipatterns

VALID_NPIS: tuple[str, ...] = (
    "1003000118",
    "1003000126",
    "1003000134",
    "1003000142",
    "1003000159",
    "1003000167",
    "1003000175",
    "1003000183",
    "1003000191",
    "1003000209",
    "1003000217",
    "1003000225",
)

VALID_GTIN13S: tuple[str, ...] = (
    "4006381333818",
    "4006381333825",
    "4006381333832",
    "4006381333849",
    "4006381333856",
    "4006381333863",
    "4006381333870",
    "4006381333887",
    "4006381333894",
    "4006381333900",
    "4006381333917",
    "4006381333924",
)

VALID_ICD10S: tuple[str, ...] = (
    "E11.9",
    "E11.65",
    "J45.909",
    "S72.001A",
    "U07.1",
    "I25.10",
    "M54.50",
    "N18.30",
    "F32.9",
    "K21.9",
    "C50.911",
    "Z00.00",
)


def test_builtin_domain_packs_registry_and_strict_model_contracts() -> None:
    """All 6 built-in DomainPackSpecs register cleanly as StrictModels without polluting models.__init__."""
    expected_packs = ("common", "finance", "healthcare", "manufacturing", "telecom", "erp_sap")
    assert tuple(BUILTIN_DOMAIN_PACK_IDS) == expected_packs
    packs = list_domain_packs()
    assert tuple(p.pack_id for p in packs) == expected_packs

    # Guardrail: models/__init__.py (34-token headroom) must never re-export domain pack DTOs.
    assert "DomainPackSpec" not in root_models.__all__
    assert "DomainValidatorSpec" not in root_models.__all__

    # StrictModel extra="forbid" and JSON round-trip invariants across all 4 DTOs.
    for pack in packs:
        dumped = pack.model_dump(mode="json")
        restored = DomainPackSpec.model_validate(dumped)
        assert restored == pack

    with pytest.raises(ValidationError):
        DomainValidatorSpec(
            validator_id="bad",
            label="Bad",
            unexpected_field=True,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        PairedColumnRuleSpec(
            rule_id="bad",
            pair_kind="quantity_uom",
            unexpected_field=1,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        AcronymContextGuardSpec(
            acronym="sec",
            unexpected_field="x",  # type: ignore[call-arg]
        )

    sap_pack = get_domain_pack("erp_sap")
    required_sap_ddic = {
        "MANDT",
        "BUKRS",
        "KUNNR",
        "LIFNR",
        "MATNR",
        "VBELN",
        "POSNR",
        "EBELN",
        "BELNR",
        "GJAHR",
        "WERKS",
        "LGORT",
        "KOSTL",
        "PRCTR",
        "PERNR",
        "AUFNR",
        "VKORG",
        "WAERS",
        "MEINS",
    }
    sap_keys_upper = {k.upper() for k in sap_pack.acronyms}
    assert required_sap_ddic.issubset(sap_keys_upper)


def test_custom_domain_pack_registration_and_fail_closed_validation() -> None:
    """Custom DomainPackSpecs can register new validators dynamically and fail closed on missing callables."""
    custom_spec = DomainPackSpec(
        pack_id="aviation_test_pack",
        display_name="Aviation Standards Test Pack",
        validators=(
            DomainValidatorSpec(
                validator_id="iata_airport_test",
                label="IATA 3-Letter Airport Code",
                standard_authority="IATA",
                key_tier="TIER_1_GLOBAL_STANDARD",
                has_check_digit=False,
                exempt_from_surrogate_prefix=False,
                is_non_pii_bk=False,
            ),
        ),
        foreign_role_prefixes=("arrival_", "departure_"),
    )
    with pytest.raises(ValueError):
        register_domain_pack(custom_spec)

    register_domain_pack(
        custom_spec,
        validator_fns={
            "iata_airport_test": lambda s: s.strip() in {"SFO", "JFK", "LHR", "NRT"},
        },
    )
    try:
        assert get_domain_pack("aviation_test_pack").display_name == "Aviation Standards Test Pack"
        assert has_foreign_role_prefix("arrival_airport_id", table_name="flights") is True
    finally:
        unregister_domain_pack("aviation_test_pack")

    with pytest.raises(ValueError):
        unregister_domain_pack("finance")


@pytest.mark.parametrize(
    ("validator_key", "valid_samples", "invalid_samples"),
    [
        # Existing Finance backward-compatibility check-digit & format validators
        (
            "iso_17442_lei",
            ["5493001KJTIIGC8Y1R12"],
            ["5493001KJTIIGC8Y1R13", "5493001KJTIIGC8Y1R1", ""],
        ),
        (
            "iso_6166_isin",
            ["US0378331005", "GB0002634946"],
            ["US0378331006", "120378331005", "US037833100"],
        ),
        (
            "cusip",
            ["037833100", "594918104"],
            ["037833101", "594918105", "03783310"],
        ),
        # Healthcare: CMS NPI (80840-prefixed Luhn-10), ICD-10, Regenstrief LOINC Mod-10, FDA NDC
        (
            "npi",
            ["1234567893", "1003000126", "1003000118"],
            ["1234567890", "1003000127", "0000000000", "3234567897", "123456789"],
        ),
        (
            "icd10",
            ["E11.9", "J45.909", "S72.001A", "U07.1"],
            ["11E.9", "E11.", "E11.12345", "e11.9", "ORD-0001"],
        ),
        (
            "loinc",
            ["2345-7", "4548-4", "8480-6", "718-7"],
            ["2345-8", "4548-5", "8480-0", "23457", "0-0"],
        ),
        (
            "ndc",
            ["0002-3227-30", "00069-0150-30", "50242-040-62", "12345-6789-1"],
            ["0000-0000-00", "12-34-56", "0002322730"],
        ),
        # Manufacturing: GS1 GTIN (8/12/13/14), GLN (13), SSCC (18), ISO 3779 VIN Mod-11, DUNS
        (
            "gtin",
            ["96385074", "036000291452", "4006381333931", "10614141000415"],
            [
                "96385075",
                "036000291453",
                "4006381333932",
                "10614141000416",
                "0000000000000",
                "12345678901",
            ],
        ),
        (
            "gln",
            ["0614141000005", "4006381333931"],
            ["0614141000006", "036000291452", "0000000000000"],
        ),
        (
            "sscc",
            ["006141411234567890"],
            ["006141411234567897", "10614141000415", "000000000000000000"],
        ),
        (
            "vin",
            ["1M8GDM9AXKP042788", "1HGCM82633A004352"],
            [
                "1M8GDM9A0KP042788",
                "1HGCM82634A004352",
                "1HGCM82633I004352",
                "1HGCM82633O004352",
                "1HGCM82633Q004352",
                "1HGCM82633A00435",
            ],
        ),
        (
            "duns",
            ["12-345-6789", "04-123-4567"],
            ["00-000-0000", "123-45-6789", "12-345-678"],
        ),
        # Telecom: ITU-T E.164, 3GPP IMEI Luhn-10, E.212 IMSI, E.118 ICCID 19/20-digit Luhn-10
        (
            "e164",
            ["+14155552671", "+442071838750", "+81312345678"],
            ["14155552671", "+04155552671", "+12345", "+1234567890123456"],
        ),
        (
            "imei",
            ["490154203237518"],
            ["490154203237519", "000000000000000", "49015420323751"],
        ),
        (
            "imsi",
            ["310150123456789", "234150987654321"],
            ["010150123456789", "890150123456789", "31015012345678"],
        ),
        (
            "iccid",
            ["8901410321111851072", "89310410106543789305"],
            [
                "8901410321111851073",
                "89310410106543789301",
                "4901410321111851070",
                "890141032111185107",
            ],
        ),
        # Common: RFC 9562 UUIDv7 & Crockford Base32 ULID
        (
            "uuid_v7",
            ["018f3e9c-7a10-7b2d-8f1a-3c4d5e6f7081", "01901234-5678-7abc-9def-0123456789ab"],
            [
                "550e8400-e29b-41d4-a716-446655440000",
                "018f3e9c-7a10-7b2d-3f1a-3c4d5e6f7081",
                "not-a-uuid",
            ],
        ),
        (
            "ulid",
            ["01ARZ3NDEKTSV4RRFFQ69G5FAV", "7ZZZZZZZZZZZZZZZZZZZZZZZZZ"],
            [
                "81ARZ3NDEKTSV4RRFFQ69G5FAV",
                "01ARZ3NDEKTSV4RRFFQ69G5FAU",
                "01ARZ3NDEKTSV4RRFFQ69G5FAI",
                "01ARZ3NDEKTSV4RRFFQ69G5FAO",
                "01ARZ3NDEKTSV4RRFFQ69G5FA",
            ],
        ),
        # ERP / SAP: ABAP DATS YYYYMMDD valid calendar date
        (
            "sap_dats",
            ["20260315", "20240229", "99991231"],
            ["20250229", "20261301", "20260431", "00000000", "99999999", "2026-03-15"],
        ),
    ],
)
def test_domain_pack_validators_accept_valid_and_reject_bad_check_digits(
    validator_key: str,
    valid_samples: list[str],
    invalid_samples: list[str],
) -> None:
    """Verify check-digit math and format bounds across all 6 built-in DomainPacks."""
    assert validator_key in STRUCTURAL_PATTERN_KEYS
    validator_fn = PATTERN_VALIDATORS[validator_key]
    for sample in valid_samples:
        assert validator_fn(sample) is True, f"Expected {validator_key} to accept {sample!r}"
    for bad in invalid_samples:
        assert validator_fn(bad) is False, f"Expected {validator_key} to reject {bad!r}"

    ratios = compute_structural_patterns(valid_samples)
    assert ratios.get(validator_key) == 1.0


def test_quantity_uom_and_amount_currency_column_pair_detection() -> None:
    """detect_paired_columns emits quantity_uom for clinical/industrial pairs without breaking amount_currency."""
    clinical_table = TableEvidence(
        table_name="medication_orders",
        columns=[
            ColumnEvidence(
                column_name="order_id",
                data_type="VARCHAR",
                is_pk=True,
                sample_values=[f"RX-{i:04d}" for i in range(1, 13)],
            ),
            ColumnEvidence(
                column_name="dosage_mg",
                data_type="DECIMAL(10,2)",
                sample_values=["5.00", "10.00", "25.00", "50.00"],
            ),
            ColumnEvidence(
                column_name="dose_uom",
                data_type="VARCHAR",
                sample_values=["mg", "mg", "mL", "mcg"],
            ),
        ],
    )
    clinical_profs = {
        c.column_name: profile_column_evidence(c, clinical_table)[0] for c in clinical_table.columns
    }
    clinical_pairs = detect_paired_columns(
        clinical_table,
        clinical_profs,
        {},
        {c.column_name: None for c in clinical_table.columns},
    )
    assert ColumnPair(kind="quantity_uom", columns=["dosage_mg", "dose_uom"]) in clinical_pairs

    logistics_table = TableEvidence(
        table_name="shipment_lines",
        columns=[
            ColumnEvidence(
                column_name="shipment_line_id",
                data_type="VARCHAR",
                is_pk=True,
                sample_values=[f"SHP-{i:04d}" for i in range(1, 13)],
            ),
            ColumnEvidence(
                column_name="net_weight",
                data_type="DOUBLE",
                sample_values=["12.5", "18.0", "24.75", "9.2"],
            ),
            ColumnEvidence(
                column_name="weight_unit",
                data_type="VARCHAR",
                sample_values=["KGM", "KGM", "LBR", "kg"],
            ),
            ColumnEvidence(
                column_name="freight_amount",
                data_type="DECIMAL(12,2)",
                sample_values=["120.00", "250.50", "99.95", "180.00"],
            ),
            ColumnEvidence(
                column_name="freight_ccy",
                data_type="VARCHAR",
                sample_values=["USD", "EUR", "GBP", "USD"],
            ),
        ],
    )
    logistics_profs = {
        c.column_name: profile_column_evidence(c, logistics_table)[0]
        for c in logistics_table.columns
    }
    logistics_pairs = detect_paired_columns(
        logistics_table,
        logistics_profs,
        {},
        {c.column_name: None for c in logistics_table.columns},
    )
    assert ColumnPair(kind="quantity_uom", columns=["net_weight", "weight_unit"]) in logistics_pairs
    assert (
        ColumnPair(kind="amount_currency", columns=["freight_amount", "freight_ccy"])
        in logistics_pairs
    )


def test_non_finance_standard_ids_not_misclassified_as_surrogates_or_cc_pan() -> None:
    """ICD-10, sorted GTIN-13, sorted NPI, and VIN columns must have surrogate_kind == 'none' and pii_suppressed == False."""
    icd_stats = compute_column_shape_stats(VALID_ICD10S, col_name="icd10_code", sql_type="VARCHAR")
    assert icd_stats.surrogate_kind == "none"
    assert icd_stats.structural_patterns.get("icd10") == 1.0
    assert icd_stats.pii_suppressed is False

    # Sorted GTIN-13 includes '4006381333825' & '4006381333924' which start with '4' and pass Luhn;
    # must NOT be suppressed as CC_PAN and must NOT be classified as monotonic_int or prefixed_operational_id.
    gtin_stats = compute_column_shape_stats(VALID_GTIN13S, col_name="gtin", sql_type="VARCHAR")
    assert gtin_stats.surrogate_kind == "none"
    assert gtin_stats.structural_patterns.get("gtin") == 1.0
    assert gtin_stats.pii_suppressed is False

    # Sorted ascending NPIs have no leading zeros; must NOT be misclassified as monotonic_int surrogates.
    npi_stats = compute_column_shape_stats(VALID_NPIS, col_name="provider_npi", sql_type="VARCHAR")
    assert npi_stats.surrogate_kind == "none"
    assert npi_stats.structural_patterns.get("npi") == 1.0
    assert npi_stats.pii_suppressed is False

    # SAP DATS calendar dates sorted ascending must NOT be misclassified as monotonic_int surrogates.
    dats_samples = [f"202603{day:02d}" for day in range(1, 15)]
    dats_stats = compute_column_shape_stats(dats_samples, col_name="budat", sql_type="VARCHAR")
    assert dats_stats.surrogate_kind == "none"
    assert dats_stats.structural_patterns.get("sap_dats") == 1.0

    # Positive controls: genuine operational and monotonic integer surrogates remain detected.
    op_surrogate = compute_column_shape_stats(
        [f"ORD-{1000 + i}" for i in range(12)],
        col_name="order_id",
        sql_type="VARCHAR",
    )
    assert op_surrogate.surrogate_kind == "prefixed_operational_id"

    mono_surrogate = compute_column_shape_stats(
        [str(i) for i in range(1, 15)],
        col_name="row_id",
        sql_type="INTEGER",
    )
    assert mono_surrogate.surrogate_kind == "monotonic_int"


def test_dv_ap_004_and_alg_a2_exempt_tier1_healthcare_and_manufacturing_bks() -> None:
    """DV-AP-004 and Alg A.2 must exempt TIER_1_GLOBAL_STANDARD and DomainPack BKs (npi, gtin) while catching enums."""
    npi_shape = compute_column_shape_stats(VALID_NPIS, col_name="npi", sql_type="VARCHAR")
    gtin_shape = compute_column_shape_stats(VALID_GTIN13S, col_name="gtin_code", sql_type="VARCHAR")

    profile = SourceProfile(
        source_id="src_ops",
        schema_fingerprint="fp_ops_v1",
        table_count=3,
        tables=[
            TableProfile(
                table_id="src_ops:claims",
                table_name="claims",
                row_count_est=250,
                columns=[
                    ColumnProfile(
                        col_name="npi",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=12,
                        sample_values=list(VALID_NPIS[:5]),
                        shape_stats=npi_shape,
                    ),
                    ColumnProfile(
                        col_name="claim_status_code",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=3,
                        sample_values=["NEW", "PAID", "DENIED"],
                    ),
                ],
            ),
            TableProfile(
                table_id="src_ops:shipments",
                table_name="shipments",
                row_count_est=300,
                columns=[
                    ColumnProfile(
                        col_name="gtin_code",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=12,
                        sample_values=list(VALID_GTIN13S[:5]),
                        shape_stats=gtin_shape,
                    ),
                ],
            ),
        ],
    )

    certified_ir = CertifiedVaultIR(
        project_id="proj_domain_packs",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_provider",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:claims",
                        col_name="npi",
                        source_id="src_ops",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_ops",
                        table_id="src_ops:claims",
                        col_mappings={"npi": "npi"},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            ),
            CertifiedHubSpec(
                hub_name="hub_product",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:shipments",
                        col_name="gtin_code",
                        source_id="src_ops",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_ops",
                        table_id="src_ops:shipments",
                        col_mappings={"gtin_code": "gtin_code"},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            ),
            CertifiedHubSpec(
                hub_name="hub_claim_status",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:claims",
                        col_name="claim_status_code",
                        source_id="src_ops",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="src_ops",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_ops",
                        table_id="src_ops:claims",
                        col_mappings={"claim_status_code": "claim_status_code"},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            ),
        ],
    )

    diags = lint_vault_antipatterns(certified_ir, profiles=[profile])
    ap004_entities = {d.entity_name for d in diags if d.rule_id == "DV-AP-004"}
    assert "hub_provider" not in ap004_entities
    assert "hub_product" not in ap004_entities
    assert "hub_claim_status" in ap004_entities

    # Alg A.2: even with _code suffix ('gtin_code') and distinct <= 50, Tier-1 / DomainPack Hubs must NOT demote!
    draft_ir = DraftVaultIR(
        project_id="proj_domain_packs",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_provider",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:claims",
                        col_name="npi",
                        source_id="src_ops",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_ops",
                        table_id="src_ops:claims",
                        col_mappings={"npi": "npi"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_product",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:shipments",
                        col_name="gtin_code",
                        source_id="src_ops",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="src_ops",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_ops",
                        table_id="src_ops:shipments",
                        col_mappings={"gtin_code": "gtin_code"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_claim_status",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_ops:claims",
                        col_name="claim_status_code",
                        source_id="src_ops",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="src_ops",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_ops",
                        table_id="src_ops:claims",
                        col_mappings={"claim_status_code": "claim_status_code"},
                    )
                ],
            ),
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id="src_ops:claims",
                col_name="npi",
                disposition="MODELED",
                target_ref="hub_provider",
            ),
            ColumnTriageEntry(
                table_id="src_ops:shipments",
                col_name="gtin_code",
                disposition="MODELED",
                target_ref="hub_product",
            ),
            ColumnTriageEntry(
                table_id="src_ops:claims",
                col_name="claim_status_code",
                disposition="MODELED",
                target_ref="hub_claim_status",
            ),
        ],
    )
    after_a2, ref_tables = apply_alg_a2_ref_demotion(draft_ir, [profile])
    retained_hub_names = {h.hub_name for h in after_a2.hubs}
    assert "hub_provider" in retained_hub_names
    assert "hub_product" in retained_hub_names
    assert "hub_claim_status" not in retained_hub_names
    assert [r.ref_name for r in ref_tables] == ["ref_claim_status"]

    # Alg A.4 promotes DomainPack Tier-1 standard BKs ('gtin_code', 'npi') to TIER_1_GLOBAL_STANDARD + GLOBAL BKCC.
    after_a4, _ = apply_alg_a4_bkcc_and_sparse_fks(after_a2, [profile])
    by_hub = {h.hub_name: h for h in after_a4.hubs}
    assert by_hub["hub_product"].key_tier == "TIER_1_GLOBAL_STANDARD"
    assert by_hub["hub_product"].business_keys[0].bkcc_value == "GLOBAL"


def test_key_authority_and_fragility_surface_recognize_non_finance_standard_bks() -> None:
    """resolve_key_authority and scan_fragility_surface generalize beyond (_isin, _lei, _cik) to all DomainPacks."""
    assert resolve_key_authority("provider_npi", None)[:2] == ("TIER_1_GLOBAL_STANDARD", "GLOBAL")
    assert resolve_key_authority("product_gtin", None)[:2] == ("TIER_1_GLOBAL_STANDARD", "GLOBAL")
    assert resolve_key_authority("device_imei", None)[:2] == ("TIER_1_GLOBAL_STANDARD", "GLOBAL")
    assert resolve_key_authority("material_matnr", None)[0] == "TIER_2_ENTERPRISE_SOR"
    assert resolve_key_authority("issuer_lei", SemanticContext(standard_authority="ISO_17442"))[
        :2
    ] == ("TIER_1_GLOBAL_STANDARD", "GLOBAL")

    profile = SourceProfile(
        source_id="src_hc",
        schema_fingerprint="fp_hc",
        table_count=1,
        tables=[
            TableProfile(
                table_id="src_hc:providers",
                table_name="providers",
                row_count_est=100,
                columns=[
                    ColumnProfile(
                        col_name="provider_pk",
                        sql_type="INTEGER",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=100,
                        surrogate_score=0.90,
                    ),
                    ColumnProfile(
                        col_name="provider_npi",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=100,
                    ),
                    ColumnProfile(
                        col_name="supply_gtin",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=100,
                    ),
                ],
            )
        ],
    )
    empty_ir = CertifiedVaultIR(
        project_id="proj_fragility",
        ontology_version="1.0.0",
        wave_number=1,
    )
    fragility = scan_fragility_surface(empty_ir, [profile])
    assert "src_hc:providers.provider_npi" in fragility.candidate_alt_bks
    assert "src_hc:providers.supply_gtin" in fragility.candidate_alt_bks
    # Standard DomainPack BKs rank ahead of high-surrogate-score integer PKs!
    assert fragility.candidate_alt_bks.index(
        "src_hc:providers.provider_npi"
    ) < fragility.candidate_alt_bks.index("src_hc:providers.provider_pk")


def test_clinical_manufacturing_and_telecom_foreign_role_prefixes_and_own_entity_guards() -> None:
    """Clinical/manufacturing/telecom role prefixes flag foreign keys without misclassifying own-table PKs or names."""
    for table_name, fk_col in (
        ("encounters", "attending_physician_id"),
        ("claims", "referring_npi"),
        ("prescriptions", "prescribing_provider_id"),
        ("shipments", "ship_to_party_id"),
        ("invoices", "bill_to_gln"),
        ("work_orders", "workcenter_id"),
        ("call_detail_records", "originating_subscriber_id"),
        ("call_detail_records", "terminating_msisdn_id"),
        ("trades", "custodian_lei"),
    ):
        ev = ColumnEvidence(column_name=fk_col, data_type="VARCHAR", is_pk=False)
        cp = ColumnProfile(
            col_name=fk_col,
            sql_type="VARCHAR",
            nullable=True,
            is_pk=False,
            null_ratio=0.0,
            distinct_count_est=20,
        )
        assert is_fk_column(ev, table_name=table_name) is True, (
            f"Expected FK for {table_name}.{fk_col}"
        )
        assert is_foreign_fk_column(fk_col, cp) is True, f"Expected foreign FK for {fk_col}"

    # Own-table PK ('plants.plant_id') and descriptive non-key attributes ('plant_name', 'custodian_fee') are NOT FKs.
    plant_pk_ev = ColumnEvidence(column_name="plant_id", data_type="VARCHAR", is_pk=True)
    plant_pk_cp = ColumnProfile(
        col_name="plant_id",
        sql_type="VARCHAR",
        nullable=False,
        is_pk=True,
        pk_ord=1,
        null_ratio=0.0,
        distinct_count_est=20,
    )
    assert is_fk_column(plant_pk_ev, table_name="plants") is False
    assert is_foreign_fk_column("plant_id", plant_pk_cp) is False

    for non_fk_col in ("plant_name", "supplier_name", "custodian_fee", "carrier_status"):
        ev_attr = ColumnEvidence(column_name=non_fk_col, data_type="VARCHAR", is_pk=False)
        cp_attr = ColumnProfile(
            col_name=non_fk_col,
            sql_type="VARCHAR",
            nullable=True,
            is_pk=False,
            null_ratio=0.0,
            distinct_count_est=10,
        )
        assert is_fk_column(ev_attr, table_name="plants") is False
        assert is_foreign_fk_column(non_fk_col, cp_attr) is False

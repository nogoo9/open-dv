"""Layer-1 DomainPack StrictModel DTOs and core built-in packs (common, finance, erp_sap)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import KeyTierEnum, StrictModel


class DomainValidatorSpec(StrictModel):
    """Metadata specification for one structural format or check-digit validator."""

    validator_id: str
    label: str
    standard_authority: str | None = None
    key_tier: KeyTierEnum = "TIER_1_GLOBAL_STANDARD"
    has_check_digit: bool = False
    requires_surface_corroboration: bool = False
    exempt_from_surrogate_prefix: bool = True
    exempt_from_monotonic_int: bool = False
    is_non_pii_bk: bool = False
    column_tokens: tuple[str, ...] = ()
    column_suffixes: tuple[str, ...] = ()


class PairedColumnRuleSpec(StrictModel):
    """Semantic pairing rule for measure/unit column pairs within a table."""

    rule_id: str
    pair_kind: Literal["amount_currency", "quantity_uom"]
    measure_tokens: tuple[str, ...] = ()
    unit_tokens: tuple[str, ...] = ()
    excluded_measure_tokens: tuple[str, ...] = ()
    unit_validator_id: str | None = None
    grounded_measure_names: tuple[str, ...] = ()
    grounded_unit_names: tuple[str, ...] = ()


class AcronymContextGuardSpec(StrictModel):
    """Context-gated acronym expansion guard preventing false-positive query expansions."""

    acronym: str
    trigger_tokens: tuple[str, ...] = ()
    exclusion_tokens: tuple[str, ...] = ()
    injected_expansion_tokens: tuple[str, ...] = ()


class DomainPackSpec(StrictModel):
    """Complete Layer-1 DomainPack specification."""

    pack_id: str
    display_name: str
    standard_uri_prefixes: tuple[str, ...] = ()
    validators: tuple[DomainValidatorSpec, ...] = ()
    foreign_role_prefixes: tuple[str, ...] = ()
    paired_column_rules: tuple[PairedColumnRuleSpec, ...] = ()
    acronym_context_guards: tuple[AcronymContextGuardSpec, ...] = ()
    acronyms: dict[str, str] = Field(default_factory=dict)
    tier1_key_tokens: tuple[str, ...] = ()
    tier2_key_tokens: tuple[str, ...] = ()
    standard_entity_id_names: tuple[str, ...] = ()
    candidate_bk_suffixes: tuple[str, ...] = ()


def make_validator_spec(
    vid: str, lbl: str, auth: str | None = None, *,
    tier: KeyTierEnum = "TIER_1_GLOBAL_STANDARD", chk: bool = False,
    corr: bool = False, mono: bool = False, bk: bool = False,
    toks: tuple[str, ...] = (), sufs: tuple[str, ...] = (),
) -> DomainValidatorSpec:
    """Compact constructor for built-in DomainValidatorSpec entries."""
    return DomainValidatorSpec(
        validator_id=vid, label=lbl, standard_authority=auth, key_tier=tier,
        has_check_digit=chk, requires_surface_corroboration=corr,
        exempt_from_monotonic_int=mono, is_non_pii_bk=bk,
        column_tokens=toks, column_suffixes=sufs,
    )


COMMON_DOMAIN_PACK = DomainPackSpec(
    pack_id="common",
    display_name="Common Cross-Domain Standards",
    standard_uri_prefixes=("https://schema.org/", "https://ucum.org/"),
    validators=(
        make_validator_spec(
            "iso_3166_country", "ISO 3166-1 Country", "ISO_3166_1", corr=True,
            toks=("country", "country_code", "iso_country"), sufs=("_country", "_country_code"),
        ),
        make_validator_spec("uuid_v4", "RFC 4122 UUID v4", "RFC_4122", tier="TIER_3_LOCAL_SCOPED"),
        make_validator_spec("uuid_v7", "RFC 9562 UUID v7", "RFC_9562", tier="TIER_3_LOCAL_SCOPED"),
        make_validator_spec("ulid", "Crockford Base32 ULID", "ULID", tier="TIER_3_LOCAL_SCOPED"),
        make_validator_spec(
            "iso_date", "ISO 8601 Calendar Date", "ISO_8601", tier="TIER_3_LOCAL_SCOPED",
        ),
        make_validator_spec(
            "iso_timestamp", "ISO 8601 Timestamp", "ISO_8601", tier="TIER_3_LOCAL_SCOPED",
        ),
    ),
    foreign_role_prefixes=("parent_", "ultimate_", "manager_"),
    paired_column_rules=(
        PairedColumnRuleSpec(
            rule_id="quantity_uom",
            pair_kind="quantity_uom",
            measure_tokens=(
                "qty", "quantity", "weight", "wt", "mass", "volume", "vol", "length", "len",
                "width", "height", "depth", "distance", "area", "dosage", "dose", "concentration",
                "strength", "temperature", "temp", "pressure", "speed", "duration", "capacity",
                "measure", "menge", "kwmeng", "lfimg", "ntgew", "brgew",
            ),
            unit_tokens=("uom", "unit", "units", "meins", "vrkme", "gewei", "voleh"),
            excluded_measure_tokens=(
                "pct", "bps", "ratio", "rate", "amt", "amount", "price", "fee", "cost",
            ),
            grounded_measure_names=("Quantity", "Measurement", "PhysicalQuantity"),
            grounded_unit_names=("UnitOfMeasure", "MeasurementUnit"),
        ),
    ),
)

FINANCE_DOMAIN_PACK = DomainPackSpec(
    pack_id="finance",
    display_name="Financial Services & FIBO Standards",
    standard_uri_prefixes=("https://spec.edmcouncil.org/fibo/", "https://www.omg.org/spec/Commons/"),
    validators=(
        make_validator_spec(
            "iso_17442_lei", "ISO 17442 LEI", "ISO_17442", chk=True, bk=True,
            toks=("lei",), sufs=("_lei",),
        ),
        make_validator_spec(
            "iso_6166_isin", "ISO 6166 ISIN", "ISO_6166", chk=True, bk=True,
            toks=("isin",), sufs=("_isin",),
        ),
        make_validator_spec(
            "cusip", "CUSIP", "CUSIP", tier="TIER_2_ENTERPRISE_SOR", chk=True, mono=True, bk=True,
            toks=("cusip",), sufs=("_cusip",),
        ),
        make_validator_spec(
            "sedol", "SEDOL", "SEDOL", tier="TIER_2_ENTERPRISE_SOR", chk=True, mono=True, bk=True,
            toks=("sedol",), sufs=("_sedol",),
        ),
        make_validator_spec(
            "iban", "ISO 13616 IBAN", "ISO_13616", chk=True, toks=("iban",), sufs=("_iban",),
        ),
        make_validator_spec(
            "aba_routing", "US ABA Routing", "ABA", tier="TIER_2_ENTERPRISE_SOR", chk=True,
            mono=True, toks=("aba", "routing", "rtn"), sufs=("_aba", "_routing"),
        ),
        make_validator_spec(
            "swift_bic", "ISO 9362 SWIFT/BIC", "ISO_9362", corr=True, bk=True,
            toks=("bic", "swift_bic"), sufs=("_bic", "_swift_bic"),
        ),
        make_validator_spec(
            "figi", "OpenFIGI", "OMG_FIGI", chk=True, bk=True, toks=("figi",), sufs=("_figi",),
        ),
        make_validator_spec(
            "iso_4217_ccy", "ISO 4217 Currency", "ISO_4217", corr=True,
            toks=("ccy", "currency"), sufs=("_ccy", "_currency"),
        ),
    ),
    foreign_role_prefixes=(
        "custodian_", "counterparty_", "issuer_", "advisor_", "broker_",
        "auditor_", "executing_", "prime_",
    ),
    paired_column_rules=(
        PairedColumnRuleSpec(
            rule_id="amount_currency",
            pair_kind="amount_currency",
            measure_tokens=(
                "amt", "amount", "price", "nav", "value", "balance", "fee", "margin",
                "exposure", "accrual", "cash", "pledge", "principal", "notional",
            ),
            unit_tokens=("ccy", "currency", "curr"),
            excluded_measure_tokens=(
                "pct", "bps", "ratio", "qty", "shares", "count", "err", "var", "turnover", "rate",
            ),
            unit_validator_id="iso_4217_ccy",
            grounded_measure_names=("MonetaryAmount", "MonetaryPrice"),
            grounded_unit_names=("Currency", "CurrencyIdentifier"),
        ),
    ),
    acronym_context_guards=(
        AcronymContextGuardSpec(
            acronym="sec",
            trigger_tokens=("filing", "cik", "13f", "10k", "edgar", "regulator"),
            exclusion_tokens=("second", "seconds", "sector", "security_id"),
            injected_expansion_tokens=("securities", "exchange", "commission"),
        ),
    ),
    acronyms={
        "nav": "net asset value", "lei": "legal entity identifier",
        "isin": "international securities identification number",
        "cusip": "committee on uniform security identification procedures",
        "sedol": "stock exchange daily official list",
        "figi": "financial instrument global identifier",
        "mic": "market identifier code", "bic": "business identifier code",
        "cik": "central index key", "iban": "international bank account number",
        "aba": "american bankers association", "aum": "assets under management",
    },
    tier1_key_tokens=("LEI", "ISIN", "FIGI", "BIC", "SWIFT_BIC", "MIC", "IBAN"),
    tier2_key_tokens=("CUSIP", "CIK", "SEDOL", "ABA"),
    standard_entity_id_names=(
        "lei", "lei_code", "isin", "cusip", "sedol", "mic", "figi", "iban",
        "swift_bic", "bic", "cik",
    ),
    candidate_bk_suffixes=(
        "_isin", "_lei", "_cik", "_cusip", "_sedol", "_figi", "_iban", "_bic", "_mic",
    ),
)

ERP_SAP_DOMAIN_PACK = DomainPackSpec(
    pack_id="erp_sap",
    display_name="ERP & SAP S/4HANA DDIC Standards",
    validators=(
        make_validator_spec(
            "sap_dats", "SAP ABAP DATS Date", "SAP_DDIC", tier="TIER_2_ENTERPRISE_SOR",
            mono=True, toks=("dats", "budat", "bldat", "erdat", "aedat"), sufs=("_dats",),
        ),
    ),
    acronyms={
        "MANDT": "client mandant", "BUKRS": "company code", "KUNNR": "customer number",
        "LIFNR": "vendor supplier number", "MATNR": "material number",
        "VBELN": "sales and distribution document number",
        "POSNR": "item number of sd document", "EBELN": "purchasing document number",
        "BELNR": "accounting document number", "GJAHR": "fiscal year", "WERKS": "plant",
        "LGORT": "storage location", "KOSTL": "cost center", "PRCTR": "profit center",
        "PERNR": "personnel number", "AUFNR": "order number", "VKORG": "sales organization",
        "WAERS": "currency key", "MEINS": "base unit of measure",
    },
    tier2_key_tokens=("MATNR", "KUNNR", "LIFNR", "VBELN", "EBELN", "BELNR", "PERNR", "AUFNR"),
    standard_entity_id_names=(
        "matnr", "kunnr", "lifnr", "vbeln", "ebeln", "belnr", "pernr", "aufnr",
    ),
    candidate_bk_suffixes=(
        "_matnr", "_kunnr", "_lifnr", "_vbeln", "_ebeln", "_belnr", "_pernr", "_aufnr",
    ),
)

"""Layer-1 built-in vertical DomainPacks (healthcare, manufacturing, telecom)."""

from __future__ import annotations

from opendv.models._domain_pack_builtins import DomainPackSpec, make_validator_spec

HEALTHCARE_DOMAIN_PACK = DomainPackSpec(
    pack_id="healthcare",
    display_name="Healthcare HL7 FHIR & OHDSI Standards",
    standard_uri_prefixes=("http://hl7.org/fhir/", "https://ohdsi.org/"),
    validators=(
        make_validator_spec(
            "npi", "CMS National Provider Identifier", "CMS_NPI", chk=True, mono=True, bk=True,
            toks=("npi",), sufs=("_npi",),
        ),
        make_validator_spec(
            "icd10", "WHO ICD-10 / ICD-10-CM", "WHO_ICD10", corr=True,
            toks=("icd10", "icd10_cm"), sufs=("_icd10",),
        ),
        make_validator_spec(
            "loinc", "Regenstrief LOINC", "REGENSTRIEF_LOINC", chk=True, bk=True,
            toks=("loinc",), sufs=("_loinc",),
        ),
        make_validator_spec(
            "ndc", "FDA National Drug Code", "FDA_NDC", corr=True, bk=True,
            toks=("ndc",), sufs=("_ndc",),
        ),
    ),
    foreign_role_prefixes=(
        "attending_", "admitting_", "referring_", "prescribing_",
        "rendering_", "ordering_", "guarantor_",
    ),
    acronyms={
        "npi": "national provider identifier", "mrn": "medical record number",
        "icd": "international classification of diseases",
        "icd10": "international classification of diseases tenth revision",
        "loinc": "logical observation identifiers names and codes", "ndc": "national drug code",
        "snomed": "systematized nomenclature of medicine",
        "rxnorm": "normalized names for clinical drugs",
        "hcpcs": "healthcare common procedure coding system",
        "cpt": "current procedural terminology", "drg": "diagnosis related group",
        "ehr": "electronic health record", "fhir": "fast healthcare interoperability resources",
    },
    tier1_key_tokens=("NPI", "LOINC", "ICD10", "NDC", "SNOMED", "RXNORM"),
    tier2_key_tokens=("MRN", "DEA"),
    standard_entity_id_names=("npi", "loinc", "ndc", "mrn", "snomed", "rxnorm"),
    candidate_bk_suffixes=("_npi", "_loinc", "_ndc", "_mrn", "_snomed", "_rxnorm"),
)

MANUFACTURING_DOMAIN_PACK = DomainPackSpec(
    pack_id="manufacturing",
    display_name="Manufacturing ISA-95 & GS1 Supply Chain",
    standard_uri_prefixes=("https://gs1.org/voc/", "https://isa.org/isa95/"),
    validators=(
        make_validator_spec(
            "gtin", "GS1 GTIN", "GS1_GTIN", chk=True, mono=True, bk=True,
            toks=("gtin", "ean", "upc"), sufs=("_gtin", "_ean", "_upc"),
        ),
        make_validator_spec(
            "gln", "GS1 GLN", "GS1_GLN", chk=True, mono=True, bk=True,
            toks=("gln",), sufs=("_gln",),
        ),
        make_validator_spec(
            "sscc", "GS1 SSCC", "GS1_SSCC", chk=True, mono=True, bk=True,
            toks=("sscc",), sufs=("_sscc",),
        ),
        make_validator_spec(
            "vin", "ISO 3779 VIN", "ISO_3779", chk=True, bk=True, toks=("vin",), sufs=("_vin",),
        ),
        make_validator_spec(
            "duns", "D&B D-U-N-S", "DNB_DUNS", corr=True, bk=True, toks=("duns",), sufs=("_duns",),
        ),
    ),
    foreign_role_prefixes=(
        "assembly_", "component_", "supplier_", "plant_", "workcenter_",
        "carrier_", "ship_to_", "bill_to_",
    ),
    acronyms={
        "gtin": "global trade item number", "gln": "global location number",
        "sscc": "serial shipping container code", "vin": "vehicle identification number",
        "duns": "data universal numbering system", "bom": "bill of materials",
        "sku": "stock keeping unit", "uom": "unit of measure",
        "mes": "manufacturing execution system",
        "scada": "supervisory control and data acquisition",
        "plc": "programmable logic controller",
        "oee": "overall equipment effectiveness", "wip": "work in process",
        "lot": "production lot", "mpn": "manufacturer part number",
    },
    tier1_key_tokens=("GTIN", "GLN", "SSCC", "VIN", "DUNS"),
    tier2_key_tokens=("SKU", "MPN"),
    standard_entity_id_names=("gtin", "gln", "sscc", "vin", "duns", "sku", "mpn"),
    candidate_bk_suffixes=("_gtin", "_gln", "_sscc", "_vin", "_duns", "_sku", "_mpn"),
)

TELECOM_DOMAIN_PACK = DomainPackSpec(
    pack_id="telecom",
    display_name="Telecom TM Forum SID & ITU-T Standards",
    standard_uri_prefixes=("https://tmforum.org/oda/",),
    validators=(
        make_validator_spec(
            "e164", "ITU-T E.164", "ITU_E164", corr=True,
            toks=("e164", "msisdn"), sufs=("_e164", "_msisdn"),
        ),
        make_validator_spec(
            "imei", "3GPP IMEI", "3GPP_IMEI", chk=True, mono=True, bk=True,
            toks=("imei",), sufs=("_imei",),
        ),
        make_validator_spec(
            "imsi", "ITU-T E.212 IMSI", "ITU_E212", corr=True, mono=True,
            toks=("imsi",), sufs=("_imsi",),
        ),
        make_validator_spec(
            "iccid", "ITU-T E.118 ICCID", "ITU_E118", chk=True, mono=True, bk=True,
            toks=("iccid",), sufs=("_iccid",),
        ),
    ),
    foreign_role_prefixes=("originating_", "terminating_", "roaming_", "subscriber_"),
    acronyms={
        "msisdn": "mobile station international subscriber directory number",
        "imsi": "international mobile subscriber identity",
        "imei": "international mobile equipment identity",
        "iccid": "integrated circuit card identifier", "e164": "itu e164 telephone number",
        "cdr": "call detail record", "udr": "usage detail record", "apn": "access point name",
        "plmn": "public land mobile network", "mcc": "mobile country code",
        "mnc": "mobile network code", "lac": "location area code",
        "tac": "tracking area code", "enb": "evolved node b", "gnb": "next generation node b",
    },
    tier1_key_tokens=("E164", "IMEI", "IMSI", "ICCID", "MSISDN"),
    standard_entity_id_names=("imei", "iccid", "imsi", "msisdn", "e164"),
    candidate_bk_suffixes=("_imei", "_iccid", "_imsi", "_msisdn", "_e164"),
)

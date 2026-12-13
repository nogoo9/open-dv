"""Deterministic, offline-CI-safe 5-domain evaluation corpus & gold oracles (Slice 3.4)."""

from __future__ import annotations

import csv
import json
import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

BENCHMARK_DOMAIN_IDS: Final[tuple[str, ...]] = (
    "asset_management_fibo",
    "healthcare_fhir_omop",
    "manufacturing_isa95_gs1",
    "telecom_saas_tmf",
    "legacy_erp_sap_ddic",
)

# Verified check-digit standard identifiers (Slice 2.1 / 2.2 validators):
VALID_LEIS: Final[tuple[str, ...]] = (
    "HWUPKR0MPOU8FGXBT394",
    "INR2EJN1ERAN0W5ZP974",
    "549300AM0BENCH000371",
    "549300AM0BENCH000468",
    "549300AM0BENCH000953",
    "549300AM0BENCH001050",
)
VALID_ISINS: Final[tuple[str, ...]] = (
    "US67066G1040",
    "US0378331005",
    "US5949181045",
    "US8800041068",
    "US8800051034",
    "US8800091055",
)
VALID_CUSIPS: Final[tuple[str, ...]] = (
    "67066G104",
    "037833100",
    "594918104",
    "880004106",
    "880005103",
    "880009105",
)
VALID_NPIS: Final[tuple[str, ...]] = (
    "1234567893",
    "1345678902",
    "1456789019",
    "1567890128",
    "1678901236",
    "1789012345",
)
VALID_ICD10S: Final[tuple[str, ...]] = ("E11.9", "I10.0", "J18.9", "I25.10", "N18.3", "E78.5")
VALID_LOINCS: Final[tuple[str, ...]] = ("8480-6", "8462-4", "29463-7", "8310-5", "8867-4", "4548-4")
VALID_GTINS: Final[tuple[str, ...]] = (
    "00012345600012",
    "00012345600029",
    "00012345600036",
    "00012345600043",
    "00012345600050",
    "00012345600067",
    "00012345600074",
    "00012345600081",
    "00012345600098",
    "00012345600104",
    "00012345600111",
    "00012345600128",
)
VALID_GLNS: Final[tuple[str, ...]] = (
    "0614141000012",
    "0614141000029",
    "0614141000036",
    "0614141000043",
)
VALID_VINS: Final[tuple[str, ...]] = (
    "1HGCM82613A004351",
    "1HGCM82633A004352",
    "1HGCM82653A004353",
    "1HGCM82673A004354",
    "1HGCM82693A004355",
    "1HGCM82603A004356",
    "1HGCM82623A004357",
    "1HGCM82643A004358",
    "1HGCM82663A004359",
    "1HGCM82623A004360",
    "1HGCM82643A004361",
    "1HGCM82663A004362",
)
VALID_E164S: Final[tuple[str, ...]] = (
    "+14155550101",
    "+14155550102",
    "+14155550103",
    "+14155550104",
    "+442079460105",
    "+493090182106",
)
VALID_IMEIS: Final[tuple[str, ...]] = (
    "356938035643809",
    "356938035643817",
    "356938035643825",
    "356938035643833",
    "356938035643841",
    "356938035643858",
    "356938035643866",
    "356938035643874",
    "356938035643882",
    "356938035643890",
    "356938035643908",
    "356938035643916",
)
VALID_UUIDV7S: Final[tuple[str, ...]] = tuple(
    f"0193a8f0-{i}a00-7b00-8c00-00000000000{i}" for i in range(1, 7)
)


@dataclass(frozen=True, slots=True)
class CompetencyQuestionSpec:
    """Domain Competency Question specification pairing Graph A concepts with Mart grain checks."""

    cq_id: str
    question_text: str
    required_concepts: tuple[str, ...]
    required_relationships: tuple[str, ...]
    grain_key_columns: tuple[str, ...]
    expected_min_rows: int = 1


@dataclass(frozen=True, slots=True)
class FiveDomainBenchmarkFixture:
    """Complete offline multi-source fixture and ground-truth oracle for one target domain."""

    domain_id: str
    reference_pack_id: str
    domain_dir: Path
    structured_sources: tuple[tuple[str, str, Path], ...]
    wave2_sources: tuple[tuple[str, str, Path], ...]
    sidecar_paths: tuple[Path, ...]
    ddic_sidecars: dict[str, Path]
    sql_query_logs: tuple[str, ...]
    glossary_yaml: str
    gold_concepts: frozenset[str]
    gold_relationships: frozenset[str]
    gold_enumerations: frozenset[str]
    gold_pii_columns: frozenset[str]
    gold_fastrfd_nuclei: dict[str, frozenset[tuple[str, ...]]]
    gold_aind_edges: frozenset[tuple[str, tuple[str, ...], str, tuple[str, ...]]]
    gold_paired_columns: frozenset[tuple[str, str, str]]
    required_highlight_keys: tuple[str, ...]
    competency_questions: tuple[CompetencyQuestionSpec, ...]


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def _write_sqlite(path: Path, ddl: str, table_rows: dict[str, list[tuple[Any, ...]]]) -> Path:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(ddl)
        for tbl, rows in table_rows.items():
            if rows:
                ph = ",".join("?" for _ in rows[0])
                conn.executemany(f"INSERT INTO {tbl} VALUES ({ph})", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def _build_asset_management_domain(base_dir: Path) -> FiveDomainBenchmarkFixture:
    d = base_dir / "asset_management_fibo"
    d.mkdir(parents=True, exist_ok=True)
    ciks = ("0000320193", "0000789019", "0001045810", "0000034088", "0000019617", "0000886982")
    names = ("Apple Inc", "Microsoft Corp", "NVIDIA Corp", "Exxon Mobil", "JPMorgan", "Goldman")
    tkrs = ("AAPL", "MSFT", "NVDA", "XOM", "JPM", "GS")
    fciks = ("0001166559", "0001067983", "0001364742", "0001029091")

    ibor_db = _write_sqlite(
        d / "am_ibor.sqlite",
        """
        CREATE TABLE issuers (lei_code TEXT PRIMARY KEY, cik TEXT NOT NULL, company_name TEXT NOT NULL, exchange_mic TEXT NOT NULL);
        CREATE TABLE securities (isin TEXT PRIMARY KEY, cusip TEXT NOT NULL, ticker TEXT NOT NULL, lei_code TEXT NOT NULL, security_type TEXT NOT NULL, currency_cd TEXT NOT NULL);
        CREATE TABLE institutional_filers (filer_cik TEXT PRIMARY KEY, filer_name TEXT NOT NULL);
        CREATE TABLE holdings_13f (holding_id TEXT PRIMARY KEY, filer_cik TEXT NOT NULL, isin TEXT NOT NULL, shares INTEGER NOT NULL, market_value_usd REAL NOT NULL, custodian_fee_bps REAL NOT NULL, haircut_bps REAL NOT NULL, as_of_date DATE NOT NULL);
        CREATE TABLE yield_curves (curve_id TEXT PRIMARY KEY, observation_date DATE NOT NULL, rate_2y REAL NOT NULL, rate_10y REAL NOT NULL, spread_10y_2y REAL NOT NULL);
        CREATE TABLE portfolio_nav_history (portfolio_code TEXT NOT NULL, share_class TEXT NOT NULL, as_of_date DATE NOT NULL, applied_dts DATE NOT NULL, nav_per_share REAL NOT NULL, aum_usd REAL NOT NULL, restatement_reason TEXT NOT NULL, PRIMARY KEY (portfolio_code, share_class, applied_dts));
        CREATE TABLE ref_breach_severity (severity_code TEXT PRIMARY KEY, severity_label TEXT NOT NULL);
        """,
        {
            "issuers": [(VALID_LEIS[i], ciks[i], names[i], "XNAS" if i < 3 else "XNYS") for i in range(6)],
            "securities": [(VALID_ISINS[i], VALID_CUSIPS[i], tkrs[i], VALID_LEIS[i], "EQ_CS" if i < 4 else "FI_CB", "USD") for i in range(6)],
            "institutional_filers": [(fc, f"Filer {k + 1}") for k, fc in enumerate(fciks)],
            "holdings_13f": [(f"HLD-{i + 1:04d}", fciks[i % 4], VALID_ISINS[i % 6], 1000 * (i + 1), 1_500_000.0 + i * 250_000.0, 12.5 + (i % 4) * 2.5, 50.0 + (i % 3) * 25.0, "2026-03-31") for i in range(24)],
            "yield_curves": [("YC-2026-03-30", "2026-03-30", 4.10, 4.35, 0.25), ("YC-2026-03-31", "2026-03-31", 4.60, 4.20, -0.40)],
            "portfolio_nav_history": [("PORT-ALPHA", "INST-A", "2026-03-31", "2026-03-31", 104.25, 52_125_000.0, "INITIAL"), ("PORT-BETA", "INST-I", "2026-03-31", "2026-03-31", 98.40, 49_200_000.0, "INITIAL")],
            "ref_breach_severity": [("COMPLIANT", "Compliant"), ("SOFT_WARN", "Soft Warning"), ("HARD_BREACH", "Hard Breach")],
        },
    )

    wide_pq = d / "am_esg_stewardship_wide.parquet"
    pq.write_table(
        pa.Table.from_pydict(
            {
                "esg_rating_id": [f"ESG-{(i % 5) + 1:03d}" for i in range(60)],
                "isin": [VALID_ISINS[i % 6] for i in range(60)],
                "filer_cik": [fciks[i % 4] for i in range(60)],
                "esg_provider_code": [("MSCI_ESG", "SUSTAINALYTICS", "ISS_ESG", "MSCI_ESG", "MOODYS_ESG")[i % 5] for i in range(60)],
                "esg_overall_grade": [("AAA", "AA", "BBB", "A", "BB")[i % 5] for i in range(60)],
                "carbon_disclosure_id": [f"CARB-{(i % 9) + 1:03d}" for i in range(60)],
                "scope1_tco2e": [1200.0 + (i % 9) * 450.0 for i in range(60)],
                "carbon_intensity_tco2e_per_musd": [465.0 if (i % 9) in (3, 7) else 115.0 + (i % 9) * 15.0 for i in range(60)],
                "proxy_ballot_id": [f"BAL-{(i % 11) + 1:04d}" for i in range(60)],
                "proposal_category": ["CLIMATE_TRANSITION" if (i % 11) % 2 == 0 else "AI_GOVERNANCE" for i in range(60)],
                "vote_cast": [("FOR", "AGAINST", "ABSTAIN")[(i % 11) % 3] for i in range(60)],
                "stewardship_officer_email": [f"officer.{(i % 11) % 4 + 1}@stewardship.example.org" for i in range(60)],
                "mandate_rule_id": [f"MND-{(i % 7) + 1:02d}" for i in range(60)],
                "mandate_policy_name": [("PARIS_ALIGNED", "NET_ZERO_2050", "SFDR_ART8", "CSRD_E1", "TCFD_CORE", "PRI_GOV", "ISSB_S2")[i % 7] for i in range(60)],
                "breach_severity": [("COMPLIANT", "SOFT_WARN", "HARD_BREACH")[(i % 7) % 3] for i in range(60)],
            }
        ),
        str(wide_pq),
    )

    w2_pq = d / "wave2_eu_custody_lei_and_drift.parquet"
    pq.write_table(
        pa.Table.from_pydict(
            {
                "custody_acct_id": [f"CUST-EU-{i + 1:03d}" for i in range(6)],
                "lei_code": list(VALID_LEIS),
                "isin": list(VALID_ISINS),
                "swift_bic": ["DEUTDEFF", "BNPAFRPP", "CHASUS33", "DEUTDEFF", "BNPAFRPP", "CHASUS33"],
                "settlement_ccy": ["EUR", "EUR", "USD", "EUR", "USD", "USD"],
                "custodian_fee_bps": [14.0, 15.5, 11.0, 18.0, 12.0, 13.5],
                "effective_dts": ["2026-04-01T00:00:00Z"] * 6,
            }
        ),
        str(w2_pq),
    )
    w2_nav = _write_csv(
        d / "wave2_bitemporal_nav_restatements.csv",
        ["portfolio_code", "share_class", "as_of_date", "applied_dts", "nav_per_share", "aum_usd", "restatement_reason"],
        [
            ["PORT-ALPHA", "INST-A", "2026-03-16", "2026-03-16", 101.10, 50_550_000.0, "LATE_RETRO_15D"],
            ["PORT-ALPHA", "INST-A", "2026-03-31", "2026-03-31", 105.00, 52_500_000.0, "SAME_DAY_RESTATEMENT"],
        ],
    )

    return FiveDomainBenchmarkFixture(
        domain_id="asset_management_fibo",
        reference_pack_id="fibo-core",
        domain_dir=d,
        structured_sources=(("am_ibor", "sqlite", ibor_db), ("am_esg_wide", "parquet", wide_pq)),
        wave2_sources=(("am_w2_custody", "parquet", w2_pq), ("am_w2_nav", "csv", w2_nav)),
        sidecar_paths=(),
        ddic_sidecars={},
        sql_query_logs=(
            "SELECT h.holding_id, f.filer_cik, s.isin, (h.market_value_usd * h.custodian_fee_bps / 10000.0) AS custodian_fee_usd FROM holdings_13f h JOIN institutional_filers f ON h.filer_cik = f.filer_cik JOIN securities s ON h.isin = s.isin JOIN issuers i ON s.lei_code = i.lei_code",
        ),
        glossary_yaml="",
        gold_concepts=frozenset({"Issuer", "Security", "InstitutionalFiler", "YieldCurve", "PortfolioNav", "EsgRating", "CarbonDisclosure", "ProxyBallot", "MandateRule"}),
        gold_relationships=frozenset({"lnk_security_issuer", "lnk_holding", "lnk_esg_security", "lnk_proxy_filer"}),
        gold_enumerations=frozenset({"ref_breach_severity"}),
        gold_pii_columns=frozenset({"am_esg_stewardship_wide.stewardship_officer_email"}),
        gold_fastrfd_nuclei={"am_esg_stewardship_wide": frozenset({("esg_rating_id",), ("carbon_disclosure_id",), ("proxy_ballot_id",), ("mandate_rule_id",)})},
        gold_aind_edges=frozenset({("securities", ("lei_code",), "issuers", ("lei_code",)), ("holdings_13f", ("filer_cik",), "institutional_filers", ("filer_cik",)), ("holdings_13f", ("isin",), "securities", ("isin",))}),
        gold_paired_columns=frozenset({("securities", "market_value_usd", "currency_cd")}),
        required_highlight_keys=("fibo_pack_grounded", "fastrfd_wide_esg_4_nuclei", "v5_wave2_bk_bkcc_locked", "retroactive_nav_restatement_pit", "basis_point_business_rule_sat"),
        competency_questions=(
            CompetencyQuestionSpec("CQ-AM-01", "Filers holding HARD_BREACH issuer securities during inverted yield curve", ("InstitutionalFiler", "Security", "Issuer", "EsgRating"), ("lnk_holding", "lnk_security_issuer"), ("filer_cik", "isin")),
            CompetencyQuestionSpec("CQ-AM-02", "Point-in-time restated NAV per (portfolio_code, share_class)", ("PortfolioNav",), (), ("portfolio_code", "share_class")),
            CompetencyQuestionSpec("CQ-AM-03", "Basis-point custodian fee USD and haircut-adjusted market value per holding", ("InstitutionalFiler", "Security"), ("lnk_holding",), ("holding_id",)),
            CompetencyQuestionSpec("CQ-AM-04", "Opposing proxy ballots per proposal category with zero PII in Zone-4", ("ProxyBallot",), (), ("proposal_category",)),
        ),
    )


def _build_healthcare_domain(base_dir: Path) -> FiveDomainBenchmarkFixture:
    d = base_dir / "healthcare_fhir_omop"
    d.mkdir(parents=True, exist_ok=True)
    ehr_db = d / "clinical_ehr.duckdb"
    if ehr_db.exists():
        ehr_db.unlink()
    conn = duckdb.connect(str(ehr_db))
    try:
        conn.execute(
            """
            CREATE TABLE pat_mstr (patient_id VARCHAR PRIMARY KEY, mrn VARCHAR NOT NULL, pat_full_name VARCHAR NOT NULL, pat_ssn VARCHAR NOT NULL, pat_dob DATE NOT NULL, sex_cd VARCHAR NOT NULL);
            CREATE TABLE practitioners (npi VARCHAR PRIMARY KEY, specialty_cd VARCHAR NOT NULL);
            CREATE TABLE diagnoses (icd10_code VARCHAR PRIMARY KEY, chapter_cd VARCHAR NOT NULL, short_desc VARCHAR NOT NULL);
            CREATE TABLE ref_encounter_status (status_code VARCHAR PRIMARY KEY, status_label VARCHAR NOT NULL);
            CREATE TABLE enc_hdr (encounter_id VARCHAR PRIMARY KEY, patient_id VARCHAR NOT NULL, att_phys_id VARCHAR NOT NULL, adm_phys_id VARCHAR NOT NULL, icd10_code VARCHAR NOT NULL, status_code VARCHAR NOT NULL, dosage_mg DOUBLE NOT NULL, dose_uom VARCHAR NOT NULL, applied_dts DATE NOT NULL);
            CREATE TABLE obs_fhir_feed (observation_id VARCHAR PRIMARY KEY, encounter_id VARCHAR NOT NULL, effective_dts TIMESTAMP NOT NULL, components_json VARCHAR NOT NULL);
            """
        )
        conn.executemany("INSERT INTO pat_mstr VALUES (?, ?, ?, ?, ?, ?)", [(f"PAT-{i + 1:04d}", f"MRN-{10000 + i}", f"Synthetic Patient {i + 1}", f"900-12-{1000 + i:04d}", f"197{i % 9}-05-14", "F" if i % 2 == 0 else "M") for i in range(20)])
        conn.executemany("INSERT INTO practitioners VALUES (?, ?)", [(VALID_NPIS[i], ("CARD", "IM", "PULM", "NEPH", "ENDO", "HOSP")[i]) for i in range(6)])
        conn.executemany("INSERT INTO diagnoses VALUES (?, ?, ?)", [(VALID_ICD10S[i], VALID_ICD10S[i][0], f"Diagnosis {i + 1}") for i in range(6)])
        conn.executemany("INSERT INTO ref_encounter_status VALUES (?, ?)", [("INP", "Inpatient"), ("DIS", "Discharged"), ("AMD", "Amended")])
        conn.executemany("INSERT INTO enc_hdr VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(f"ENC-{i + 1:05d}", f"PAT-{(i % 20) + 1:04d}", VALID_NPIS[i % 6], VALID_NPIS[(i + 1) % 6], VALID_ICD10S[i % 6], ("INP", "DIS", "AMD")[i % 3], 25.0 + (i % 4) * 12.5, "mg", f"2026-03-{(i % 28) + 1:02d}") for i in range(30)])
        conn.executemany(
            "INSERT INTO obs_fhir_feed VALUES (?, ?, ?, ?)",
            [
                (
                    f"OBS-{i + 1:05d}",
                    f"ENC-{i + 1:05d}",
                    f"2026-03-{(i % 28) + 1:02d}T08:30:00",
                    json.dumps({"resourceType": "Observation", "component": [{"loinc_code": VALID_LOINCS[0], "val_num": 118 + (i % 25), "ucum_cd": "mmHg"}, {"loinc_code": VALID_LOINCS[1], "val_num": 74 + (i % 15), "ucum_cd": "mmHg"}]}),
                )
                for i in range(30)
            ],
        )
    finally:
        conn.close()

    sidecar = _write_csv(
        d / "clinical_sidecar.csv",
        ["table_name", "column_name", "description"],
        [
            ["pat_mstr", "pat_ssn", "HIPAA regulated patient Social Security Number PII."],
            ["pat_mstr", "pat_dob", "HIPAA regulated patient birth date PII."],
            ["pat_mstr", "pat_full_name", "HIPAA regulated patient legal name PII."],
            ["enc_hdr", "att_phys_id", "Attending physician National Provider Identifier (NPI)."],
            ["enc_hdr", "adm_phys_id", "Admitting physician National Provider Identifier (NPI)."],
            ["obs_fhir_feed", "components_json", "FHIR Observation.component[] array with LOINC readings."],
        ],
    )
    return FiveDomainBenchmarkFixture(
        domain_id="healthcare_fhir_omop",
        reference_pack_id="fhir-omop-core",
        domain_dir=d,
        structured_sources=(("clinical_ehr", "duckdb", ehr_db),),
        wave2_sources=(),
        sidecar_paths=(sidecar,),
        ddic_sidecars={},
        sql_query_logs=("SELECT e.encounter_id, att.npi AS attending_npi, adm.npi AS admitting_npi FROM enc_hdr e JOIN practitioners att ON e.att_phys_id = att.npi JOIN practitioners adm ON e.adm_phys_id = adm.npi",),
        glossary_yaml="",
        gold_concepts=frozenset({"Patient", "Practitioner", "Encounter", "Condition", "Observation"}),
        gold_relationships=frozenset({"lnk_patient_encounter", "lnk_encounter_practitioner", "lnk_encounter_condition", "lnk_encounter_observation"}),
        gold_enumerations=frozenset({"ref_encounter_status"}),
        gold_pii_columns=frozenset({"pat_mstr.pat_ssn", "pat_mstr.pat_dob", "pat_mstr.pat_full_name"}),
        gold_fastrfd_nuclei={},
        gold_aind_edges=frozenset({("enc_hdr", ("patient_id",), "pat_mstr", ("patient_id",)), ("enc_hdr", ("att_phys_id",), "practitioners", ("npi",)), ("enc_hdr", ("adm_phys_id",), "practitioners", ("npi",)), ("enc_hdr", ("icd10_code",), "diagnoses", ("icd10_code",)), ("obs_fhir_feed", ("encounter_id",), "enc_hdr", ("encounter_id",))}),
        gold_paired_columns=frozenset({("enc_hdr", "dosage_mg", "dose_uom")}),
        required_highlight_keys=("fhir_omop_pack_grounded", "lateral_unnest_fhir_components_mas", "role_playing_att_adm_single_practitioner_hub", "npi_icd10_loinc_checksums_verified", "hipaa_sat_patient_pii_isolated_dv_str_021"),
        competency_questions=(
            CompetencyQuestionSpec("CQ-HC-01", "Encounters with distinct attending vs admitting physician NPIs on one Practitioner Hub", ("Encounter", "Practitioner"), ("lnk_encounter_practitioner",), ("encounter_id",)),
            CompetencyQuestionSpec("CQ-HC-02", "Unnested LOINC 8480-6 and 8462-4 component readings per FHIR observation", ("Observation", "Encounter"), ("lnk_encounter_observation",), ("observation_id", "loinc_code")),
            CompetencyQuestionSpec("CQ-HC-03", "Encounter cohort by ICD-10 diagnosis with zero HIPAA PII in Zone-4", ("Patient", "Encounter", "Condition"), ("lnk_patient_encounter", "lnk_encounter_condition"), ("icd10_code",)),
            CompetencyQuestionSpec("CQ-HC-04", "Encounter status counts joined to ref_encounter_status without fan-out", ("Encounter",), (), ("status_code",)),
        ),
    )


def _build_manufacturing_domain(base_dir: Path) -> FiveDomainBenchmarkFixture:
    d = base_dir / "manufacturing_isa95_gs1"
    d.mkdir(parents=True, exist_ok=True)
    wcs = [(f"PLT-{(i % 4) + 1:02d}", f"LN-{(i % 3) + 1:02d}", f"WC-{i + 1:03d}", "ROBOTIC" if i % 2 == 0 else "CNC", f"op{i + 1}@factory.example.com") for i in range(12)]
    uoms = ("EA", "EA", "KGM", "MTR", "EA", "LTR")
    wos = []
    for i in range(24):
        p_cd, l_cd, w_cd, _, _ = wcs[i % 12]
        gross = 0.0 if i == 0 else float(100 + i * 10)
        scrap = 0.0 if i == 0 else float(2 + (i % 5))
        wos.append((f"WO-{i + 1:05d}", p_cd, l_cd, w_cd, VALID_GTINS[i % 12], gross, gross - scrap, scrap, uoms[i % 6], f"2026-03-{(i % 28) + 1:02d}"))

    bom_rows = [
        ("BOM-01", VALID_GTINS[0], VALID_GTINS[1], 1.0, "EA"),
        ("BOM-02", VALID_GTINS[0], VALID_GTINS[2], 2.0, "KGM"),
        ("BOM-03", VALID_GTINS[1], VALID_GTINS[3], 4.0, "MTR"),
        ("BOM-04", VALID_GTINS[2], VALID_GTINS[4], 2.0, "EA"),
        ("BOM-05", VALID_GTINS[3], VALID_GTINS[5], 0.5, "LTR"),
        ("BOM-CYCLE", VALID_GTINS[5], VALID_GTINS[1], 0.05, "EA"),
    ] + [
        (f"BOM-{k + 6:02d}", VALID_GTINS[k], VALID_GTINS[(k + 1) % 12], 1.5, uoms[k % 6])
        for k in range(4, 12)
    ]

    mfg_db = _write_sqlite(
        d / "mfg_isa95.sqlite",
        """
        CREATE TABLE plants (plant_cd TEXT PRIMARY KEY, gln TEXT NOT NULL, plant_name TEXT NOT NULL);
        CREATE TABLE workcenters (plant_cd TEXT NOT NULL, line_cd TEXT NOT NULL, workcenter_cd TEXT NOT NULL, wc_category TEXT NOT NULL, operator_badge_email TEXT NOT NULL, PRIMARY KEY (plant_cd, line_cd, workcenter_cd));
        CREATE TABLE parts (gtin TEXT PRIMARY KEY, part_sku TEXT NOT NULL, part_desc TEXT NOT NULL, base_uom TEXT NOT NULL);
        CREATE TABLE part_bom (bom_edge_id TEXT PRIMARY KEY, parent_gtin TEXT NOT NULL, component_gtin TEXT NOT NULL, qty_per_assy REAL NOT NULL, assy_uom TEXT NOT NULL);
        CREATE TABLE vehicle_units (vin TEXT PRIMARY KEY, finished_gtin TEXT NOT NULL, lot_code TEXT NOT NULL, mfg_date TEXT NOT NULL);
        CREATE TABLE work_orders (wo_id TEXT PRIMARY KEY, plant_cd TEXT NOT NULL, line_cd TEXT NOT NULL, workcenter_cd TEXT NOT NULL, gtin TEXT NOT NULL, gross_qty REAL NOT NULL, good_qty REAL NOT NULL, scrap_qty REAL NOT NULL, order_uom TEXT NOT NULL, applied_dts DATE NOT NULL);
        CREATE TABLE ref_uom (uom_code TEXT PRIMARY KEY, uom_label TEXT NOT NULL);
        """,
        {
            "plants": [(f"PLT-{i + 1:02d}", VALID_GLNS[i], f"Plant {i + 1}") for i in range(4)],
            "workcenters": wcs,
            "parts": [(VALID_GTINS[i], f"PART-{i + 1:04d}", f"Part {i + 1}", uoms[i % 6]) for i in range(12)],
            "part_bom": bom_rows,
            "vehicle_units": [(VALID_VINS[i], VALID_GTINS[i % 11], f"LOT-{i + 1:03d}", "2026-03-20") for i in range(12)],
            "work_orders": wos,
            "ref_uom": [("EA", "Each"), ("KGM", "Kilogram"), ("MTR", "Meter"), ("LTR", "Liter")],
        },
    )
    return FiveDomainBenchmarkFixture(
        domain_id="manufacturing_isa95_gs1",
        reference_pack_id="isa95-gs1-core",
        domain_dir=d,
        structured_sources=(("mfg_isa95", "sqlite", mfg_db),),
        wave2_sources=(),
        sidecar_paths=(),
        ddic_sidecars={},
        sql_query_logs=("SELECT w.wo_id, CASE WHEN w.gross_qty = 0 THEN NULL ELSE w.good_qty / w.gross_qty END AS yield_ratio FROM work_orders w JOIN workcenters wc ON w.plant_cd = wc.plant_cd AND w.line_cd = wc.line_cd AND w.workcenter_cd = wc.workcenter_cd",),
        glossary_yaml="",
        gold_concepts=frozenset({"Plant", "WorkCenter", "Part", "VehicleUnit", "WorkOrder"}),
        gold_relationships=frozenset({"hal_part_bom", "lnk_plant_workcenter", "lnk_vehicle_part", "lnk_work_order_execution"}),
        gold_enumerations=frozenset({"ref_uom"}),
        gold_pii_columns=frozenset({"workcenters.operator_badge_email"}),
        gold_fastrfd_nuclei={},
        gold_aind_edges=frozenset({("work_orders", ("plant_cd", "line_cd", "workcenter_cd"), "workcenters", ("plant_cd", "line_cd", "workcenter_cd")), ("work_orders", ("gtin",), "parts", ("gtin",)), ("part_bom", ("parent_gtin",), "parts", ("gtin",)), ("part_bom", ("component_gtin",), "parts", ("gtin",)), ("vehicle_units", ("finished_gtin",), "parts", ("gtin",))}),
        gold_paired_columns=frozenset({("part_bom", "qty_per_assy", "assy_uom"), ("work_orders", "gross_qty", "order_uom")}),
        required_highlight_keys=("isa95_gs1_pack_grounded", "hal_part_bom_recursive_bridge_cycle_safe", "arity3_workcenter_composite_bk", "gtin_gln_vin_checksums_verified", "div_safe_scrap_yield_business_rule_sat"),
        competency_questions=(
            CompetencyQuestionSpec("CQ-MFG-01", "Recursive multi-level BOM explosion terminating cleanly under rework cycle", ("Part",), ("hal_part_bom",), ("root_gtin", "component_gtin", "recursion_depth")),
            CompetencyQuestionSpec("CQ-MFG-02", "DIV_SAFE scrap-yield ratio per work order including zero-output calibration runs", ("WorkCenter", "WorkOrder", "Part"), ("lnk_work_order_execution",), ("wo_id",)),
            CompetencyQuestionSpec("CQ-MFG-03", "Finished VIN lot genealogy to sub-tier component GTINs without fan-out", ("VehicleUnit", "Part"), ("lnk_vehicle_part", "hal_part_bom"), ("vin", "component_gtin")),
            CompetencyQuestionSpec("CQ-MFG-04", "Total good output per GLN plant and UNECE UOM", ("Plant", "WorkCenter", "WorkOrder"), ("lnk_plant_workcenter", "lnk_work_order_execution"), ("gln", "order_uom")),
        ),
    )


def _build_telecom_saas_domain(base_dir: Path) -> FiveDomainBenchmarkFixture:
    d = base_dir / "telecom_saas_tmf"
    d.mkdir(parents=True, exist_ok=True)
    tel_db = d / "telco_saas.duckdb"
    if tel_db.exists():
        tel_db.unlink()
    conn = duckdb.connect(str(tel_db))
    try:
        conn.execute(
            """
            CREATE TABLE accounts (account_uuid VARCHAR PRIMARY KEY, org_name VARCHAR NOT NULL, plan_struct STRUCT(plan_sku VARCHAR, seat_limit BIGINT, overage_rate_usd DECIMAL(12, 4)) NOT NULL);
            CREATE TABLE subscribers_billing (msisdn_e164 VARCHAR PRIMARY KEY, account_uuid VARCHAR NOT NULL, service_tier VARCHAR NOT NULL, subscriber_email VARCHAR NOT NULL, activated_dts DATE NOT NULL);
            CREATE TABLE subscribers_crm (msisdn_e164 VARCHAR PRIMARY KEY, account_uuid VARCHAR NOT NULL, service_tier VARCHAR, sales_region VARCHAR NOT NULL);
            CREATE TABLE devices (imei VARCHAR PRIMARY KEY, msisdn_e164 VARCHAR NOT NULL, device_model VARCHAR NOT NULL);
            CREATE TABLE subscriptions (subscription_id VARCHAR PRIMARY KEY, account_uuid VARCHAR NOT NULL, msisdn_e164 VARCHAR NOT NULL, mrr_usd DOUBLE NOT NULL, currency_cd VARCHAR NOT NULL, sla_uptime_pct DOUBLE NOT NULL, sla_class_cd VARCHAR NOT NULL, commercial_applied_dts DATE NOT NULL, sla_applied_dts DATE NOT NULL);
            CREATE TABLE saas_webhooks (webhook_id VARCHAR PRIMARY KEY, received_dts TIMESTAMP NOT NULL, payload_json VARCHAR NOT NULL);
            CREATE TABLE cdr_usage_events (cdr_event_id VARCHAR PRIMARY KEY, orig_msisdn_e164 VARCHAR NOT NULL, term_msisdn_e164 VARCHAR NOT NULL, imei VARCHAR NOT NULL, event_dts TIMESTAMP NOT NULL, duration_sec BIGINT NOT NULL, bytes_transferred BIGINT NOT NULL);
            CREATE TABLE ref_service_tier (tier_code VARCHAR PRIMARY KEY, tier_label VARCHAR NOT NULL);
            """
        )
        for i in range(6):
            conn.execute("INSERT INTO accounts VALUES (?, ?, {'plan_sku': ?, 'seat_limit': ?, 'overage_rate_usd': ?})", [VALID_UUIDV7S[i], f"Tenant {i + 1}", f"SKU-{i + 1:02d}", 50 * (i + 1), round(0.75 + i * 0.25, 4)])
        tb = ("ENTERPRISE", "CARRIER_PRO", "ENTERPRISE", "STANDARD", "CARRIER_PRO", "ENTERPRISE")
        tc = ("STANDARD", "STANDARD", None, "STANDARD", "ENTERPRISE", "STANDARD")
        conn.executemany("INSERT INTO subscribers_billing VALUES (?, ?, ?, ?, ?)", [(VALID_E164S[i], VALID_UUIDV7S[i], tb[i], f"sub{i + 1}@telco.example.com", "2026-01-15") for i in range(6)])
        conn.executemany("INSERT INTO subscribers_crm VALUES (?, ?, ?, ?)", [(VALID_E164S[i], VALID_UUIDV7S[i], tc[i], "EMEA" if i >= 4 else "NA") for i in range(6)])
        conn.executemany("INSERT INTO devices VALUES (?, ?, ?)", [(VALID_IMEIS[i], VALID_E164S[i % 6], f"5G-MODEM-{i + 1}") for i in range(12)])
        conn.executemany("INSERT INTO subscriptions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(f"SUB-{i + 1:04d}", VALID_UUIDV7S[i % 6], VALID_E164S[i % 6], 499.0 + i * 100.0, "USD", 99.95 if i % 2 == 0 else 99.99, "GOLD" if i % 2 == 0 else "PLATINUM", "2026-03-01", "2026-03-15") for i in range(18)])
        conn.executemany("INSERT INTO saas_webhooks VALUES (?, ?, ?)", [(f"WHK-{i + 1:04d}", f"2026-03-{(i % 20) + 1:02d}T12:00:00", json.dumps({"event_type": "subscription.expanded", "payload": {"subscription_id": f"SUB-{(i % 18) + 1:04d}", "account_uuid": VALID_UUIDV7S[i % 6], "mrr_delta_usd": 125.0 + i * 10.0}})) for i in range(18)])
        conn.executemany("INSERT INTO cdr_usage_events VALUES (?, ?, ?, ?, ?, ?, ?)", [(f"CDR-{i + 1:05d}", VALID_E164S[i % 6], VALID_E164S[(i + 1) % 6], VALID_IMEIS[i % 12], f"2026-03-{(i % 28) + 1:02d}T14:15:00", 45 + i * 12, 1_048_576 * (i + 1)) for i in range(36)])
        conn.executemany("INSERT INTO ref_service_tier VALUES (?, ?)", [("STANDARD", "Standard"), ("CARRIER_PRO", "Carrier Pro"), ("ENTERPRISE", "Enterprise")])
    finally:
        conn.close()

    return FiveDomainBenchmarkFixture(
        domain_id="telecom_saas_tmf",
        reference_pack_id="tmf-sid-core",
        domain_dir=d,
        structured_sources=(("telco_saas", "duckdb", tel_db),),
        wave2_sources=(),
        sidecar_paths=(),
        ddic_sidecars={},
        sql_query_logs=("SELECT b.msisdn_e164, COALESCE(b.service_tier, c.service_tier, 'STANDARD') AS canonical_service_tier FROM subscribers_billing b LEFT JOIN subscribers_crm c ON b.msisdn_e164 = c.msisdn_e164",),
        glossary_yaml="",
        gold_concepts=frozenset({"Account", "Subscriber", "Device", "Subscription", "WebhookEvent"}),
        gold_relationships=frozenset({"lnk_account_subscriber", "lnk_subscriber_device", "lnk_account_subscription", "t_lnk_cdr_usage"}),
        gold_enumerations=frozenset({"ref_service_tier"}),
        gold_pii_columns=frozenset({"subscribers_billing.subscriber_email"}),
        gold_fastrfd_nuclei={},
        gold_aind_edges=frozenset({("subscribers_billing", ("account_uuid",), "accounts", ("account_uuid",)), ("devices", ("msisdn_e164",), "subscribers_billing", ("msisdn_e164",)), ("cdr_usage_events", ("orig_msisdn_e164",), "subscribers_billing", ("msisdn_e164",)), ("cdr_usage_events", ("term_msisdn_e164",), "subscribers_billing", ("msisdn_e164",)), ("cdr_usage_events", ("imei",), "devices", ("imei",))}),
        gold_paired_columns=frozenset({("subscriptions", "mrr_usd", "currency_cd")}),
        required_highlight_keys=("tmf_sid_pack_grounded", "struct_type_and_json_webhook_extract", "e164_imei_uuidv7_verified", "t_lnk_cdr_transactional_link", "pit_lnk_subscription_two_link_sats", "query_log_coalesce_survivorship"),
        competency_questions=(
            CompetencyQuestionSpec("CQ-TEL-01", "Point-in-time MRR and SLA uptime joining 2 subscription Link-Sats via pit_lnk_subscription", ("Account", "Subscriber", "Subscription"), ("lnk_account_subscription",), ("subscription_id",)),
            CompetencyQuestionSpec("CQ-TEL-02", "CDR usage duration and bytes per originating E.164 subscriber and IMEI via t_lnk_cdr_usage", ("Subscriber", "Device"), ("t_lnk_cdr_usage",), ("orig_msisdn_e164", "imei")),
            CompetencyQuestionSpec("CQ-TEL-03", "Canonical E.164 service tier under billing-over-CRM COALESCE survivorship with zero PII", ("Subscriber",), (), ("msisdn_e164",)),
            CompetencyQuestionSpec("CQ-TEL-04", "Webhook JSON-path expansion MRR and StructType seat limits per UUIDv7 account", ("Account", "Subscription"), ("lnk_account_subscription",), ("account_uuid",)),
        ),
    )


def _build_legacy_erp_sap_domain(base_dir: Path) -> FiveDomainBenchmarkFixture:
    d = base_dir / "legacy_erp_sap_ddic"
    d.mkdir(parents=True, exist_ok=True)
    c_nfc = "Kundennummer_Änderung"
    c_nfd = unicodedata.normalize("NFD", "Währung_Code")
    c_cjk = "顧客ランク"
    vbap, lips = [], []
    for i in range(30):
        vb = f"{900001 + i:010d}"
        for pos in (10, 20):
            ps, qty = f"{pos:06d}", float(pos // 5)
            vbap.append(("100", vb, ps, f"{500001 + ((i + pos) % 15):010d}", qty, "EA", round(qty * 125.0, 2)))
            lips.append(("100", vb, ps, qty, "EA"))

    kna1_rows = [
        ("100" if i < 20 else "200", f"{100001 + (i % 20):010d}", f"Kunde {i + 1}", f"DE-TAX-99{1000 + i}", "20260301", "EUR", "VIP_A" if i % 2 == 0 else "STD_B", "00000000" if i == 0 else f"202602{(i % 27) + 1:02d}")
        for i in range(30)
    ]
    bseg_rows = []
    for i in range(60):
        mandt = "100" if i % 2 == 0 else "200"
        k_idx = (i * 7) % 10
        c_idx = (i % 5) + 1
        p_idx = (i % 3) + 1
        bseg_rows.append((
            mandt,
            "1000",
            f"{700001 + (i // 3):010d}",
            "2026",
            f"{(i % 3) + 1:03d}",
            f"{100001 + k_idx:010d}",
            850.0 + i * 35.0,
            f"CC-{c_idx:03d}",
            f"Kostenstelle {mandt}-{c_idx}",
            f"mgr{c_idx}.{mandt}@erp.example.de",
            f"PC-{p_idx:02d}",
            ("DACH", "EMEA", "APAC")[(p_idx + (0 if mandt == "100" else 1)) % 3],
            f"ProfitCenter {mandt}-{p_idx}",
        ))

    sap_db = _write_sqlite(
        d / "sap_erp_zerofk.sqlite",
        f"""
        CREATE TABLE KNA1 (MANDT TEXT NOT NULL, KUNNR TEXT NOT NULL, NAME1 TEXT NOT NULL, STCD1_TAX_PII TEXT NOT NULL, "{c_nfc}" TEXT NOT NULL, "{c_nfd}" TEXT NOT NULL, "{c_cjk}" TEXT NOT NULL, ERDAT TEXT NOT NULL, PRIMARY KEY (MANDT, KUNNR));
        CREATE TABLE CRM_KUNNR_XREF (MANDT TEXT NOT NULL, CUST_INT_NO INTEGER NOT NULL, CRM_TIER TEXT NOT NULL, PRIMARY KEY (MANDT, CUST_INT_NO));
        CREATE TABLE MARA (MANDT TEXT NOT NULL, MATNR TEXT NOT NULL, MTART TEXT NOT NULL, NTGEW REAL NOT NULL, GEWEI TEXT NOT NULL, PRIMARY KEY (MANDT, MATNR));
        CREATE TABLE VBAK (MANDT TEXT NOT NULL, VBELN TEXT NOT NULL, KUNNR TEXT NOT NULL, AUART TEXT NOT NULL, ERDAT TEXT NOT NULL, WAERK TEXT NOT NULL, PRIMARY KEY (MANDT, VBELN));
        CREATE TABLE VBAP (MANDT TEXT NOT NULL, VBELN TEXT NOT NULL, POSNR TEXT NOT NULL, MATNR TEXT NOT NULL, KWMENG REAL NOT NULL, VRKME TEXT NOT NULL, NETWR REAL NOT NULL, PRIMARY KEY (MANDT, VBELN, POSNR));
        CREATE TABLE LIPS_DELIV (CLNT_CD TEXT NOT NULL, DOC_NR TEXT NOT NULL, POS_IDX TEXT NOT NULL, LFIMG REAL NOT NULL, MEINS TEXT NOT NULL, PRIMARY KEY (CLNT_CD, DOC_NR, POS_IDX));
        CREATE TABLE BSEG_WIDE (MANDT TEXT NOT NULL, BUKRS TEXT NOT NULL, BELNR TEXT NOT NULL, GJAHR TEXT NOT NULL, BUZEI TEXT NOT NULL, KUNNR TEXT NOT NULL, DMBTR REAL NOT NULL, KOSTL TEXT NOT NULL, KOSTL_TXT TEXT NOT NULL, KOSTL_MGR_EMAIL TEXT NOT NULL, PRCTR TEXT NOT NULL, PRCTR_SEG TEXT NOT NULL, PRCTR_TXT TEXT NOT NULL, PRIMARY KEY (MANDT, BUKRS, BELNR, GJAHR, BUZEI));
        """,
        {
            "KNA1": kna1_rows,
            "CRM_KUNNR_XREF": [
                ("100" if i < 15 else "200", 100001 + (i % 15), "PLATINUM" if i % 3 == 0 else "GOLD")
                for i in range(25)
            ],
            "MARA": [("100", f"{500001 + i:010d}", "FERT" if i % 2 == 0 else "HALB", 12.5 + i, "KGM") for i in range(15)],
            "VBAK": [("100", f"{900001 + i:010d}", f"{100001 + (i % 20):010d}", ("OR", "RE", "CR")[i % 3], "00000000" if i == 0 else f"202603{(i % 27) + 1:02d}", "EUR") for i in range(30)],
            "VBAP": vbap,
            "LIPS_DELIV": lips,
            "BSEG_WIDE": bseg_rows,
        },
    )

    dd02t = _write_csv(d / "DD02T.csv", ["TABNAME", "DDLANGUAGE", "DDTEXT"], [["KNA1", "E", "Customer Master"], ["MARA", "E", "Material Data"], ["VBAK", "E", "Sales Document Header"], ["VBAP", "E", "Sales Document Item"], ["LIPS_DELIV", "E", "Delivery Item"], ["BSEG_WIDE", "E", "Accounting & Controlling Segment"]])
    dd03l = _write_csv(d / "DD03L.csv", ["TABNAME", "FIELDNAME", "ROLLNAME", "DOMNAME", "KEYFLAG", "DATATYPE", "LENG"], [["KNA1", "KUNNR", "KUNNR", "KUNNR", "X", "CHAR", 10], ["KNA1", "STCD1_TAX_PII", "STCD1", "STCD1", "", "CHAR", 16], ["MARA", "MATNR", "MATNR", "MATNR", "X", "CHAR", 10], ["VBAK", "VBELN", "VBELN_VA", "VBELN", "X", "CHAR", 10], ["VBAK", "AUART", "AUART", "AUART", "", "CHAR", 4], ["VBAK", "ERDAT", "ERDAT", "DATUM", "", "DATS", 8], ["VBAP", "POSNR", "POSNR_VA", "POSNR", "X", "NUMC", 6], ["BSEG_WIDE", "KOSTL", "KOSTL", "KOSTL", "", "CHAR", 10], ["BSEG_WIDE", "PRCTR", "PRCTR", "PRCTR", "", "CHAR", 10]])
    dd04t = _write_csv(d / "DD04T.csv", ["ROLLNAME", "DDLANGUAGE", "DDTEXT", "SCRTEXT_L"], [["KUNNR", "E", "Customer Number", "Sold-To Customer ID"], ["STCD1", "E", "Tax Number 1 PII", "Confidential Tax ID"], ["MATNR", "E", "Material Number", "Material SKU"], ["VBELN_VA", "E", "Sales Document", "Sales Order ID"], ["AUART", "E", "Sales Document Type", "Order Type"], ["ERDAT", "E", "Created On", "Creation Date"], ["POSNR_VA", "E", "Sales Document Item", "Order Line Item"], ["KOSTL", "E", "Cost Center", "Controlling Cost Center"], ["PRCTR", "E", "Profit Center", "Controlling Profit Center"]])
    dd07t = _write_csv(d / "DD07T.csv", ["DOMNAME", "DOMVALUE_L", "DDLANGUAGE", "DDTEXT"], [["AUART", "OR", "E", "Standard Order"], ["AUART", "RE", "E", "Returns"], ["AUART", "CR", "E", "Credit Memo"]])
    ora = _write_csv(d / "ALL_COL_COMMENTS.csv", ["OWNER", "TABLE_NAME", "COLUMN_NAME", "COMMENTS"], [["SAPSR3", "CRM_KUNNR_XREF", "CUST_INT_NO", "Integer customer key matching zero-padded KNA1.KUNNR"], ["SAPSR3", "LIPS_DELIV", "DOC_NR", "Referenced sales order VBELN"], ["SAPSR3", "LIPS_DELIV", "POS_IDX", "Referenced sales order item POSNR"], ["SAPSR3", "BSEG_WIDE", "KOSTL_MGR_EMAIL", "Confidential PII email of cost center manager"]])

    return FiveDomainBenchmarkFixture(
        domain_id="legacy_erp_sap_ddic",
        reference_pack_id="erp_sap",
        domain_dir=d,
        structured_sources=(("sap_erp", "sqlite", sap_db),),
        wave2_sources=(),
        sidecar_paths=(ora,),
        ddic_sidecars={"DD02T": dd02t, "DD03L": dd03l, "DD04T": dd04t, "DD07T": dd07t, "ALL_COL_COMMENTS": ora},
        sql_query_logs=("SELECT v.MANDT, v.VBELN, k.KUNNR AS sold_to_customer, x.CRM_TIER, p.POSNR, p.NETWR FROM VBAK v JOIN KNA1 k ON v.MANDT = k.MANDT AND v.KUNNR = k.KUNNR JOIN CRM_KUNNR_XREF x ON k.MANDT = x.MANDT AND CAST(k.KUNNR AS INTEGER) = x.CUST_INT_NO JOIN VBAP p ON v.MANDT = p.MANDT AND v.VBELN = p.VBELN JOIN LIPS_DELIV d ON p.MANDT = d.CLNT_CD AND p.VBELN = d.DOC_NR AND p.POSNR = d.POS_IDX WHERE v.ERDAT <> '00000000'",),
        glossary_yaml="",
        gold_concepts=frozenset({"ErpCustomer", "ErpMaterial", "SalesOrder", "SalesOrderItem", "AccountingSegment", "CostCenter", "ProfitCenter"}),
        gold_relationships=frozenset({"sal_erp_customer_xref", "lnk_sales_order_customer", "lnk_sales_order_item", "lnk_order_item_material", "lnk_order_delivery_item", "lnk_bseg_posting"}),
        gold_enumerations=frozenset({"ref_sap_order_type"}),
        gold_pii_columns=frozenset({"KNA1.STCD1_TAX_PII", "BSEG_WIDE.KOSTL_MGR_EMAIL"}),
        gold_fastrfd_nuclei={"BSEG_WIDE": frozenset({("KUNNR",), ("MANDT", "KOSTL"), ("MANDT", "PRCTR")})},
        gold_aind_edges=frozenset({("CRM_KUNNR_XREF", ("MANDT", "CUST_INT_NO"), "KNA1", ("MANDT", "KUNNR")), ("VBAK", ("MANDT", "KUNNR"), "KNA1", ("MANDT", "KUNNR")), ("VBAP", ("MANDT", "VBELN"), "VBAK", ("MANDT", "VBELN")), ("VBAP", ("MANDT", "MATNR"), "MARA", ("MANDT", "MATNR")), ("LIPS_DELIV", ("CLNT_CD", "DOC_NR", "POS_IDX"), "VBAP", ("MANDT", "VBELN", "POSNR"))}),
        gold_paired_columns=frozenset({("MARA", "NTGEW", "GEWEI"), ("VBAP", "KWMENG", "VRKME"), ("LIPS_DELIV", "LFIMG", "MEINS")}),
        required_highlight_keys=("zerofk_sap_ddic_and_oracle_sidecars_extracted", "char10_zero_padded_vs_int_kunnr_containment", "zero_lexical_composite_3col_aind", "sap_dats_00000000_sentinel_safe", "unicode_nfc_umlaut_cjk_tokenized", "fastrfd_bseg_wide_3_nuclei"),
        competency_questions=(
            CompetencyQuestionSpec("CQ-ERP-01", "Net sales order value per sold-to customer reconciling CHAR(10) KUNNR with INT CRM tier and zero tax PII", ("ErpCustomer", "SalesOrder", "SalesOrderItem"), ("lnk_sales_order_customer", "lnk_sales_order_item"), ("mandt", "kunnr")),
            CompetencyQuestionSpec("CQ-ERP-02", "Composite (MANDT, VBELN, POSNR) order-to-delivery fulfillment quantities without fan-out", ("SalesOrderItem", "ErpMaterial"), ("lnk_order_delivery_item", "lnk_order_item_material"), ("mandt", "vbeln", "posnr")),
            CompetencyQuestionSpec("CQ-ERP-03", "Order counts by DD07T sales order type handling '00000000' SAP DATS sentinels", ("SalesOrder",), (), ("auart",)),
            CompetencyQuestionSpec("CQ-ERP-04", "BSEG posting total per FastRFD Cost Center (KOSTL) and CJK customer rank", ("CostCenter", "ErpCustomer", "AccountingSegment"), ("lnk_bseg_posting",), ("kostl", "cjk_rank")),
        ),
    )


def generate_five_domain_benchmark_corpus(base_dir: Path) -> dict[str, FiveDomainBenchmarkFixture]:
    """Deterministically materialize all 5 Issue #279 evaluation domains offline in base_dir."""
    out = Path(base_dir)
    out.mkdir(parents=True, exist_ok=True)
    builders = (
        ("asset_management_fibo", _build_asset_management_domain),
        ("healthcare_fhir_omop", _build_healthcare_domain),
        ("manufacturing_isa95_gs1", _build_manufacturing_domain),
        ("telecom_saas_tmf", _build_telecom_saas_domain),
        ("legacy_erp_sap_ddic", _build_legacy_erp_sap_domain),
    )
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {did: ex.submit(fn, out) for did, fn in builders}
        return {did: futs[did].result() for did, _ in builders}


__all__ = [
    "BENCHMARK_DOMAIN_IDS",
    "VALID_CUSIPS",
    "VALID_E164S",
    "VALID_GLNS",
    "VALID_GTINS",
    "VALID_ICD10S",
    "VALID_IMEIS",
    "VALID_ISINS",
    "VALID_LEIS",
    "VALID_LOINCS",
    "VALID_NPIS",
    "VALID_UUIDV7S",
    "VALID_VINS",
    "CompetencyQuestionSpec",
    "FiveDomainBenchmarkFixture",
    "generate_five_domain_benchmark_corpus",
]

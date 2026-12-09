"""Deterministic builder for the cryptic 4-table Asset Management enrichment benchmark SQLite DB."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Final

DEFAULT_SQLITE_PATH: Final[Path] = Path(__file__).resolve().parent / "am_cryptic.sqlite"

# (sec_uid, isin_cd, cusip_cd, tkr, iss_lei, iss_cik, iss_nm, c_int_tco2, esg_r, bch_sev, exch_mic, ccy_cd, sec_typ_cd, ctry_inc)
_ISSUERS: Final[tuple[tuple[str, str, str], ...]] = (
    ("HWUPKR0MPOU8FGXBT394", "0000320193", "Apple Inc"),
    ("INR2EJN1ERAN0W5ZP974", "0000789019", "Microsoft Corp"),
    ("549300AM0BENCH000371", "0001045810", "NVIDIA Corp"),
    ("549300AM0BENCH000468", "0000034088", "Exxon Mobil Corp"),
    ("549300AM0BENCH000565", "0000093410", "Chevron Corp"),
    ("549300AM0BENCH000662", "0000753308", "NextEra Energy Inc"),
    ("549300AM0BENCH000759", "0001652044", "Alphabet Inc"),
    ("549300AM0BENCH000856", "0001018724", "Amazon.com Inc"),
    ("549300AM0BENCH000953", "0000019617", "JPMorgan Chase & Co"),
    ("549300AM0BENCH001050", "0000886982", "Goldman Sachs Group"),
    ("549300AM0BENCH001147", "0001364742", "BlackRock Inc"),
    ("549300AM0BENCH001244", "0000070858", "Bank of America Corp"),
)

_SECURITIES: Final[tuple[tuple[str, str, str, int, float, str, str, str, str, str, str], ...]] = (
    ("SEC_0001", "US67066G1040", "67066G104", 2, 118.4, "AAA", "COMPLIANT", "XNAS", "USD", "EQ_CS", "US"),
    ("SEC_0002", "US0378331005", "037833100", 0, 92.1, "AAA", "COMPLIANT", "XNAS", "USD", "EQ_CS", "US"),
    ("SEC_0003", "US5949181045", "594918104", 1, 105.7, "AAA", "COMPLIANT", "XNAS", "USD", "EQ_CS", "US"),
    ("SEC_0004", "US8800041068", "880004106", 3, 468.5, "BBB", "HARD_BREACH", "XNYS", "USD", "EQ_CS", "US"),
    ("SEC_0005", "US8800051034", "880005103", 4, 412.0, "BBB", "HARD_BREACH", "XNYS", "USD", "EQ_CS", "US"),
    ("SEC_0006", "US8800061017", "880006101", 5, 295.3, "AA", "SOFT_WARN", "XNYS", "USD", "EQ_CS", "US"),
    ("SEC_0007", "US8800071099", "880007109", 6, 134.8, "AA", "COMPLIANT", "XNAS", "USD", "EQ_CS", "US"),
    ("SEC_0008", "US8800081072", "880008107", 7, 260.4, "A", "SOFT_WARN", "XNAS", "USD", "EQ_CS", "US"),
    ("SEC_0009", "US8800091055", "880009105", 8, 178.9, "A", "COMPLIANT", "XNYS", "USD", "FI_CB", "US"),
    ("SEC_0010", "US8800101037", "880010103", 9, 190.2, "A", "COMPLIANT", "XNYS", "USD", "FI_CB", "US"),
    ("SEC_0011", "US8800111010", "880011101", 10, 140.0, "AA", "COMPLIANT", "XNYS", "USD", "EQ_CS", "US"),
    ("SEC_0012", "US8800121092", "880012109", 11, 210.6, "A", "COMPLIANT", "XNYS", "USD", "FI_CB", "US"),
    ("SEC_0013", "US8800131075", "880013107", 0, 88.4, "AAA", "COMPLIANT", "XLON", "EUR", "FI_CB", "DE"),
    ("SEC_0014", "US8800141058", "880014105", 1, 112.0, "AAA", "COMPLIANT", "XETR", "EUR", "FI_CB", "DE"),
    ("SEC_0015", "US8800151024", "880015102", 2, 129.5, "AA", "COMPLIANT", "XLON", "GBP", "EQ_ADR", "GB"),
    ("SEC_0016", "US8800161007", "880016100", 3, 492.3, "BBB", "HARD_BREACH", "XLON", "GBP", "FI_CB", "GB"),
    ("SEC_0017", "US8800171089", "880017108", 4, 435.8, "BBB", "HARD_BREACH", "XETR", "EUR", "FI_CB", "CH"),
    ("SEC_0018", "US8800181062", "880018106", 5, 310.1, "AA", "SOFT_WARN", "XETR", "EUR", "FI_CB", "CH"),
    ("SEC_0019", "US8800191046", "880019104", 6, 145.2, "AA", "COMPLIANT", "XLON", "USD", "EQ_ADR", "GB"),
    ("SEC_0020", "US8800201027", "880020102", 7, 275.0, "A", "SOFT_WARN", "XNAS", "USD", "FI_CB", "US"),
    ("SEC_0021", "US8800211000", "880021100", 8, 165.4, "A", "COMPLIANT", "XNYS", "USD", "EQ_ADR", "CH"),
    ("SEC_0022", "US8800221082", "880022108", 9, 382.6, "BBB", "HARD_BREACH", "XNYS", "USD", "FI_CB", "US"),
    ("SEC_0023", "US8800231065", "880023106", 10, 150.0, "AA", "COMPLIANT", "XETR", "EUR", "EQ_CS", "DE"),
    ("SEC_0024", "US8800241049", "880024104", 11, 361.9, "BBB", "HARD_BREACH", "XLON", "GBP", "FI_CB", "GB"),
)

_TICKERS: Final[tuple[str, ...]] = (
    "NVDA", "AAPL", "MSFT", "XOM", "CVX", "NEE", "GOOGL", "AMZN",
    "JPM", "GS", "BLK", "BAC", "AAPL_EU", "MSFT_EU", "NVDA_LN", "XOM_LN",
    "CVX_CH", "NEE_CH", "GOOG_LN", "AMZN_B", "JPM_CH", "GS_B", "BLK_EU", "BAC_LN",
)

_FILER_CIKS: Final[tuple[str, ...]] = (
    "0001166559",
    "0001067983",
    "0001364742",
    "0001029091",
    "0000937515",
    "0001423053",
)
_PRIME_BROKERS: Final[tuple[str, ...]] = ("PB_GSCO", "PB_JPMC", "PB_MSCO", "PB_BAML")
_PROP_CATS: Final[tuple[str, ...]] = ("CLIMATE_TRANSITION", "AI_GOVERNANCE")
_VOTES_CAST: Final[tuple[str, ...]] = ("FOR", "AGAINST", "ABSTAIN")
_ESC_TIERS: Final[tuple[str, ...]] = (
    "DIALOGUE",
    "BOARD_LETTER",
    "CO_FILING",
    "DIVESTMENT_REVIEW",
)
_OFFICER_CONTACTS: Final[tuple[str, ...]] = (
    "elena.vance@example.com; 212-555-0101",
    "marcus.chen@example.org; (415) 555-0102",
    "priya.nair@example.net; 646-555-0103",
    "david.miller@example.com; 312-555-0104",
)
_CPTY_LEIS: Final[tuple[str, ...]] = (
    "549300AM0BENCH000953",
    "549300AM0BENCH001050",
    "549300AM0BENCH001244",
    "549300AM0BENCH001147",
    "549300AM0BENCH000468",
    "549300AM0BENCH000565",
)
_AS_OF_DATES: Final[tuple[str, ...]] = (
    "2025-01-31",
    "2025-02-28",
    "2025-03-31",
    "2025-04-30",
    "2025-05-31",
    "2025-06-30",
)
_HC_BPS_VALS: Final[tuple[float, ...]] = (25.0, 50.0, 100.0, 250.0)


def build_am_cryptic_sqlite(db_path: Path = DEFAULT_SQLITE_PATH) -> Path:
    """Create the deterministic 4-table cryptic, FK-less SQLite benchmark database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE sec_master (
                sec_uid TEXT PRIMARY KEY,
                isin_cd TEXT NOT NULL UNIQUE,
                cusip_cd TEXT NOT NULL UNIQUE,
                tkr TEXT NOT NULL UNIQUE,
                iss_lei TEXT NOT NULL,
                iss_cik TEXT NOT NULL,
                iss_nm TEXT NOT NULL,
                c_int_tco2 REAL NOT NULL,
                esg_r TEXT NOT NULL,
                bch_sev TEXT NOT NULL,
                exch_mic TEXT NOT NULL,
                ccy_cd TEXT NOT NULL,
                sec_typ_cd TEXT NOT NULL,
                ctry_inc TEXT NOT NULL
            );

            CREATE TABLE pos_holdings (
                pos_id TEXT PRIMARY KEY,
                f_cik TEXT NOT NULL,
                pb_id TEXT NOT NULL,
                sec_uid TEXT NOT NULL,
                nav_usd REAL NOT NULL,
                pos_dt TEXT NOT NULL,
                bch_sev TEXT NOT NULL
            );

            CREATE TABLE proxy_votes (
                vote_id TEXT PRIMARY KEY,
                iss_lei TEXT NOT NULL,
                prop_cat TEXT NOT NULL,
                v_cast TEXT NOT NULL,
                esc_t TEXT NOT NULL,
                off_contact TEXT NOT NULL
            );

            CREATE TABLE otc_coll_sched (
                coll_id TEXT PRIMARY KEY,
                cp_lei TEXT NOT NULL,
                sec_isin TEXT NOT NULL,
                hc_bps REAL NOT NULL,
                val_dt TEXT NOT NULL
            );
            """
        )

        sec_rows = []
        pos_rows = []
        vote_rows = []
        coll_rows = []

        for idx, sec in enumerate(_SECURITIES):
            sec_uid, isin_cd, cusip_cd, iss_idx, c_int, esg_r, bch_sev, mic, ccy, styp, ctry = sec
            iss_lei, iss_cik, iss_nm = _ISSUERS[iss_idx]
            tkr = _TICKERS[idx]
            sec_rows.append(
                (
                    sec_uid,
                    isin_cd,
                    cusip_cd,
                    tkr,
                    iss_lei,
                    iss_cik,
                    iss_nm,
                    c_int,
                    esg_r,
                    bch_sev,
                    mic,
                    ccy,
                    styp,
                    ctry,
                )
            )
            pos_rows.append(
                (
                    f"POS_{idx + 1:04d}",
                    _FILER_CIKS[idx % len(_FILER_CIKS)],
                    _PRIME_BROKERS[idx % len(_PRIME_BROKERS)],
                    sec_uid,
                    round(12_500_000.0 + (idx * 3_450_000.0), 2),
                    _AS_OF_DATES[idx % len(_AS_OF_DATES)],
                    bch_sev,
                )
            )
            vote_rows.append(
                (
                    f"PV_{idx + 1:04d}",
                    iss_lei,
                    _PROP_CATS[idx % len(_PROP_CATS)],
                    _VOTES_CAST[idx % len(_VOTES_CAST)],
                    _ESC_TIERS[idx % len(_ESC_TIERS)],
                    _OFFICER_CONTACTS[idx % len(_OFFICER_CONTACTS)],
                )
            )
            coll_rows.append(
                (
                    f"COL_{idx + 1:04d}",
                    _CPTY_LEIS[idx % len(_CPTY_LEIS)],
                    isin_cd,
                    _HC_BPS_VALS[idx % len(_HC_BPS_VALS)],
                    _AS_OF_DATES[idx % len(_AS_OF_DATES)],
                )
            )

        cur.executemany(
            "INSERT INTO sec_master VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            sec_rows,
        )
        cur.executemany(
            "INSERT INTO pos_holdings VALUES (?, ?, ?, ?, ?, ?, ?)",
            pos_rows,
        )
        cur.executemany(
            "INSERT INTO proxy_votes VALUES (?, ?, ?, ?, ?, ?)",
            vote_rows,
        )
        cur.executemany(
            "INSERT INTO otc_coll_sched VALUES (?, ?, ?, ?, ?)",
            coll_rows,
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


if __name__ == "__main__":
    out = build_am_cryptic_sqlite()
    print(f"Wrote {out} ({out.stat().st_size} bytes)")

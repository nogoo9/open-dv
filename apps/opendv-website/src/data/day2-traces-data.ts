import type { DiagramNodeTrace } from "./diagram-schema";

export const DAY2_TRACES: readonly DiagramNodeTrace[] = [
	{
		id: "pb-domain",
		label: "1. New Domain / Policy",
		subtitle: "+W002 Additive Entities",
		inputBadge: "NEW DATA + PDF",
		inputTitle: "Add ESG Stewardship Parquet & Custody PDF Rules",
		inputCode:
			"Wave 1 already live: vw_holdings_current\nNew Wave 2 files attached:\n  - am_esg_stewardship_proxy.parquet\n  - am_custody_and_voting_guide.pdf (p.4)\n  - steward contact_email (PII)",
		inputNote:
			"On Day 2, teams rarely replace the whole warehouse—they onboard a brand-new subject area alongside what already works.",
		logicBadge: "LOCK-W001 + DV-AP-009",
		logicTitle: "Why Naive SQL Breaks vs. Open-DV Additive Ops",
		logicSteps: [
			"Naive SQL mixes ESG columns and steward emails straight into old tables—forcing schema rewrites and risking PII leaks into BI reports.",
			"Open-DV freezes Wave 1 tables behind LOCK-W001 and creates additive Wave 2 tables (hub_stewardship_case, lnk_issuer_case).",
			"PII columns automatically isolate into sat_stewardship_contact_pii while Wave 1's vw_holdings_current never changes.",
		],
		outputBadge: "V002__WAVE_2.SQL",
		outputTitle: "Additive Tables Attached to hub_issuer",
		outputCode:
			"CREATE TABLE raw_vault.hub_stewardship_case (...);\nCREATE TABLE raw_vault.lnk_issuer_case (...);\nCREATE TABLE raw_vault.sat_stewardship_contact_pii (...);\n-- Wave 1 tables altered: 0 | Dropped: 0",
		gateNote:
			"Verified by V5 (0 Wave 1 locks touched) + V6b (DV-AP-009 PII split) + V6 (:memory: DuckDB proof).",
		inputFragment:
			"am_esg_stewardship_proxy.parquet + am_custody_and_voting_guide.pdf",
		logicRule:
			"Links new carbon intensity Satellites onto locked Hub Issuer via cusip with zero rewrites.",
		outputHandoff: "Existing BI views on Wave 1 keep running identically.",
		formalSpec: {
			summary:
				"EVO-01 appends raw/business Satellites onto sealed Hubs without altering keys.",
			ruleCodes: ["EVO-01", "+W002"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "pb-ext",
		label: "2. New Columns on Old Table",
		subtitle: "EXT Companion (epoch=2)",
		inputBadge: "SCHEMA DRIFT",
		inputTitle: "Vendor adds 'sub_advisor_code' to 13F Holdings",
		inputCode:
			"Wave 1 locked: sat_holding_position (shares, market_value_usd)\nDay-2 feed adds 2 extra columns:\n  + sub_advisor_code (VARCHAR)\n  + filing_amendment_flag (BOOLEAN)",
		inputNote:
			"Adding columns inside an existing hash-diffed Satellite changes SAT_HASH_DIFF for every historical row—causing false change storms.",
		logicBadge: "DV-EVO-006 + EXT SAT",
		logicTitle: "Why In-Place ALTER Fails & Companion EXT Solves It",
		logicSteps: [
			"Gate V5 (DV-EVO-006) explicitly blocks adding columns in-place to a locked Satellite so old SAT_HASH_DIFF digests stay valid forever.",
			"Instead of rewriting history, Open-DV spawns a companion Extension Satellite (sat_holding_ext_w2) with extends_sat_name & companion_epoch = 2.",
			"Z3/Z4 views left-join the new EXT Satellite cleanly alongside the untouched Wave 1 Satellite.",
		],
		outputBadge: "EXT EPOCH=2",
		outputTitle: "Companion Extension Satellite Generated",
		outputCode:
			"CREATE TABLE raw_vault.sat_holding_ext_w2 (\n  lnk_hld_hk BYTEA, load_dts TIMESTAMP,\n  sub_advisor_code VARCHAR, filing_amendment_flag BOOLEAN,\n  sat_hashdiff BYTEA  -- hashed independently from W1!\n);",
		gateNote:
			"Verified by V5 (DV-EVO-006 epoch > prior & Iceberg high-water-mark field_id guard).",
		inputFragment:
			"New sub_advisor_code + filing_amendment_flag fields for existing positions",
		logicRule:
			"Places new columns into a companion Extension Satellite (epoch=2) rather than widening locked DDL.",
		outputHandoff:
			"Zero ALTER TABLE locks or full historical backfill reloads.",
		formalSpec: {
			summary: "EXT epoch=2 preserves monotonic IRField.field_id invariants.",
			ruleCodes: ["EVO-03", "EVO-04"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "pb-sal",
		label: "3. New ID System",
		subtitle: "sal_issuer_lei Same-As Link",
		inputBadge: "ID MISMATCH",
		inputTitle: "EU Custody Feed Uses 20-Char LEI Instead of CUSIP",
		inputCode:
			"Wave 1 key (hub_issuer): cusip = '037833100' (US)\nWave 3 EU Parquet:\n  issuer_lei = 'HWUPKR0MPOU8FGXBT394' (Apple LEI)\n  Need combined US + EU exposure in Z4 Mart!",
		inputNote:
			"Overwriting CUSIP primary keys breaks every US historical link. Keeping them disconnected breaks global rollups.",
		logicBadge: "SAME-AS LINK (SAL)",
		logicTitle: "Keep Both Keys Immutable & Bridge via SAL",
		logicSteps: [
			"Gate V5 (DV-EVO-003) forbids changing locked Hub business keys on hub_issuer.",
			"Open-DV adds hub_issuer_eu_lei (with its own TIER_1 GLOBAL LEI key) and connects both via a Same-As Link (sal_issuer_lei).",
			"Downstream Z3 Bridge / Z4 Mart resolves US CUSIP and EU LEI into one unified Apple exposure view.",
		],
		outputBadge: "SAL_ISSUER_LEI",
		outputTitle: "Zero-Rewrite Cross-System Identity Bridge",
		outputCode:
			"CREATE TABLE raw_vault.sal_issuer_lei (\n  sal_lei_hk BYTEA, issuer_hk BYTEA, eu_lei_hk BYTEA,\n  load_dts TIMESTAMP, rec_src VARCHAR\n);\n-- '037833100' (CUSIP) <-> 'HWUPKR0MPOU8FGXBT394' (LEI)",
		gateNote:
			"Verified by V1 (bipartite Hub-Link DAG) + V5 (LOCK-W001 hub_issuer key preserved).",
		inputFragment:
			"wave2_eu_custody_lei_and_drift.parquet -> lei_code='54930010000000000010'",
		logicRule:
			"Never overwrites SEC CUSIP keys; bridges European LEI codes via a dedicated Same-As Link.",
		outputHandoff: "Cross-jurisdiction reporting without mutating Wave 1 Hubs.",
		formalSpec: {
			summary:
				"Same-As Link sal_* preserves Hub key hashes across regulatory regimes.",
			ruleCodes: ["EVO-02", "Same-As Link"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "pb-restatement",
		label: "4. Restated History",
		subtitle: "Bi-Temporal applied_dts + EVO-04",
		inputBadge: "BI-TEMPORAL + EVO-04",
		inputTitle: "NAV Restates 216.28 -> 245.00 + Precision Widens",
		inputCode:
			"wave2_bitemporal_nav_restatements.csv:\n  Oct 20 close:  as_of=2026-10-20 | applied=Oct 20 | 216.28\n  Nov 20 restate: as_of=2026-10-20 | applied=Nov 20 | 245.00\nSchema tweak: INT -> BIGINT / DECIMAL(18,4) widen",
		inputNote:
			"Regulated audits need both what you knew on Oct 20 AND what you restated on Nov 20—plus safe column type growth.",
		logicBadge: "EVO-04 + APPLIED_DTS",
		logicTitle: "Preserve Both Truths & Allow Only Lossless Widening",
		logicSteps: [
			"sat_fund_nav keeps both rows using two timestamps (as_of_date business date + applied_dts correction timestamp) instead of SQL UPDATE.",
			"WaveMigrator allows lossless widening (EVO-04: INT -> BIGINT) while V5 (DV-EVO-007/008) blocks narrowing or tightening NOT NULL.",
			"Z4 latest views show 245.00 while audit queries can time-travel back to Oct 20 and still read 216.28.",
		],
		outputBadge: "BOTH ROWS KEPT",
		outputTitle: "Bi-Temporal History + Lossless DDL",
		outputCode:
			"-- Both audit states preserved in raw_vault.sat_fund_nav:\n2026-10-20 | 2026-10-20T18:00Z | 216.28 | INITIAL_CLOSE\n2026-10-20 | 2026-11-20T09:30Z | 245.00 | DIVIDEND_RESTATE\nALTER TABLE ... ALTER COLUMN shares TYPE BIGINT; -- EVO-04 OK",
		gateNote:
			"Verified by V3 (bi-temporal immutability) + V5 (DV-EVO-007 lossless widening only).",
		inputFragment: "2026-10-20 NAV 216.28 restated on 2026-11-20 to 245.00",
		logicRule:
			"Appends the restated row with new applied_dts timestamp so audits see both as-reported and restated figures.",
		outputHandoff:
			"Lossless numeric type widening without breaking historical snapshots.",
		formalSpec: {
			summary:
				"EVO-04 lossless widening + bi-temporal PIT joins guarantee replayable audits.",
			ruleCodes: ["EVO-04", "EVO-07"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
];

import type { DiagramNodeTrace } from "./diagram-schema";

export const VAULT_TRACES_B: readonly DiagramNodeTrace[] = [
	{
		id: "trace-sat",
		label: "3. Satellites & PII",
		subtitle: "sat_holding_position + sat_contact_pii",
		inputBadge: "DESCRIPTIVE + PII ATTRS",
		inputTitle: "Split Non-Key Attrs & Quarantine is_pii=true",
		inputCode:
			"Non-Key Attributes:\n  - shares=300000000, market_value_usd=69000000000\n  - nav_per_share=216.28 (Oct 20) -> 245.00 (Nov 20 restate)\n  - contact_email='steward@example.com' (is_pii=true)",
		inputNote:
			"In Data Vault, Hubs hold only IDs. Descriptive columns and restatements live in append-only Satellites—grouped by parent Hub/Link and split by sensitivity.",
		logicBadge: "DV-AP-009 + DELTA",
		logicTitle: "How Open-DV Splits Satellites & Tracks History",
		logicSteps: [
			"Payload columns attached to lnk_holding become sat_holding_position with a deterministic SAT_HASH_DIFF digest across all non-key values.",
			"On re-run, unchanged SAT_HASH_DIFF rows skip duplicate inserts (V6 delta suppression). When NAV restates (216.28 -> 245.00), both rows stay preserved.",
			"Rule V6b / DV-AP-009 splits any attribute flagged is_pii=true into an isolated sat_contact_pii table so analytics never leak emails.",
		],
		outputBadge: "APPEND-ONLY SATS",
		outputTitle: "sat_fund_nav (Restatement Kept) + Isolated PII Sat",
		outputCode:
			"-- sat_fund_nav (append-only):\n2026-10-20 | 2026-10-20T18:00Z | nav=216.28 | hashdiff=a19c..\n2026-10-20 | 2026-11-20T09:30Z | nav=245.00 | hashdiff=f83d..\n\n-- sat_contact_pii (isolated from BI/Mart):\nsteward_hk | <MASKED_PII> | record_source=custody_pdf",
		gateNote:
			"Verified by V6 (SAT_HASH_DIFF delta suppression & Ghost row) + V6b (DV-AP-009 PII split).",
		inputFragment:
			"HLD_BRK_001 -> shares=300000000, market_value_usd=69000000000, contact_email (is_pii)",
		logicRule:
			"SAT_HASH_DIFF suppresses identical re-runs while isolating PII attributes in dedicated Satellites.",
		outputHandoff:
			"Full restatement timeline in sat_* plus quarantined sat_contact_pii.",
		formalSpec: {
			summary:
				"SAT_HASH_DIFF delta suppression verified under V6 dynamic DuckDB proof and V6b DV-AP-009.",
			ruleCodes: ["SAT_HASH_DIFF", "DV-AP-009"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "trace-biz",
		label: "Z3 Business Vault",
		subtitle: "pit_holding_daily + bsat_holding_rules",
		inputBadge: "PERFORMANCE & BIZ RULES",
		inputTitle: "Why Raw Vault Alone Is Slow for Queries",
		inputCode:
			"Querying Raw Vault directly for 2026-10-20 requires:\n  - Joining 2 Hubs + 1 Link + N Satellites + Enum ref_*\n  - Finding max(load_dts) <= snapshot_date per Satellite\n  - Recomputing portfolio weight % and ESG threshold (> 350.0) on every read",
		inputNote:
			"Open-DV never alters Z2 Raw Vault for query speed or computed KPIs. Instead, Business Vault derives helper tables on top of Z2.",
		logicBadge: "Z3 PIT + BRG + BSAT",
		logicTitle: "What Open-DV Generates Inside Z3 Business Vault",
		logicSteps: [
			"pit_holding_daily (PIT): Pre-aligns snapshot dates with the winning hub_hk + sat_holding_position load_dts (falling back to 1900-01-01 Ghost row when missing).",
			"brg_filer_exposure (Bridge): Flattens multi-hop Hub <-> Link <-> Hub keys so analysts skip 5-way raw joins.",
			"bsat_holding_rules (Business Sat): Materializes auditable formulas (weight_pct, esg_hard_breach) cleanly separated from Z2 raw data.",
		],
		outputBadge: "Z3 DERIVED TABLES",
		outputTitle: "pit_holding_daily + bsat_holding_rules",
		outputCode:
			"snapshot   | lnk_hld_hk | sat_ldts            | weight_pct | hard_breach\n-----------+------------+---------------------+------------+------------\n2026-10-20 | SHA256(..) | 2026-10-20T18:00:00 | 14.20%     | FALSE\n-- Zero joins into sat_contact_pii allowed in Z3!",
		gateNote:
			"Verified by V6 (Ghost record 1900-01-01 alignment) + V7/V8 horizon checks.",
		inputFragment:
			"Stewardship threshold rule + multi-satellite snapshot dates",
		logicRule:
			"Aligns uneven Satellite effective timestamps via Ghost rows so joins stay fast and null-safe.",
		outputHandoff: "Clean equi-join keys for Z4 Information Mart views.",
		formalSpec: {
			summary:
				"Zero Key (-1/-2) and Ghost records guarantee lossless outer joins.",
			ruleCodes: ["PIT", "Bridge", "V3"],
			whitepaperAnchor: "#5-10k-table-scale-memory-sample-row-proof-11-targets",
		},
	},
	{
		id: "trace-mart",
		label: "Z4 Information Mart",
		subtitle: "vw_holdings_current + vw_stewardship_alerts",
		inputBadge: "ANALYST CONSUMPTION",
		inputTitle: "Z3 Business Vault + Z0 ref_* -> Clean SQL Views",
		inputCode:
			"Inputs into Z4 Information Mart view:\n  - Z3: pit_holding_daily, brg_filer_exposure, bsat_holding_rules\n  - Z2: hub natural business keys & sat metric columns\n  - Z0: ref_investment_discretion label lookup",
		inputNote:
			"BI tools and analysts shouldn't need binary hash keys or Data Vault internals just to read daily holdings.",
		logicBadge: "11 SQL TARGETS",
		logicTitle: "How Open-DV Compiles Z4 Information Mart",
		logicSteps: [
			"Projects human-readable business keys (holding_id, cusip, ticker), friendly enum labels (SOLE), and Z3 computed metrics (weight_pct).",
			"Drops internal binary hashes (*_hk, hashdiff) from consumption views and excludes sat_*_pii.",
			"Compiles cleanly from CertifiedVaultIR v2.0 to 11 targets (DuckDB, Snowflake, BigQuery, Databricks, Postgres, dbt, etc.).",
		],
		outputBadge: "Z4 SQL VIEW",
		outputTitle: "information_mart.vw_holdings_current",
		outputCode:
			"SELECT holding_id, ticker, cusip, shares, weight_pct, discretion_label\nFROM information_mart.vw_holdings_current;\n-- -> HLD_BRK_001 | AAPL | 037833100 | 300000000 | 14.20% | Sole voting/inv",
		gateNote:
			"Compiled by Step 7 SQLGlot / dbt emitters after L1 + V1–V6b pass.",
		inputFragment:
			"Upstream Raw + Business Vault tables on certified Wave revision",
		logicRule:
			"Projects flattened analyst views tailored to BI dashboards and regulatory reports.",
		outputHandoff: "Ready-to-run SQL across 8 dialects or dbt metadata models.",
		formalSpec: {
			summary:
				"V5 enforces monotonic field_id and dialect identifier byte limits.",
			ruleCodes: ["V5", "Step 7 v7"],
			whitepaperAnchor: "#5-10k-table-scale-memory-sample-row-proof-11-targets",
		},
	},
];

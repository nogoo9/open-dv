import type { DiagramSectionData } from "./diagram-schema";
import sampleProof from "./fixtures/sample-proof-rows.json";
import { VAULT_COMPONENTS_A } from "./vault-arch-cards";
import { VAULT_COMPONENTS_B } from "./vault-arch-cards-b";
import { VAULT_TRACES_A } from "./vault-traces-data";
import { VAULT_TRACES_B } from "./vault-traces-data-b";

const zones = sampleProof.zones;
const faults = sampleProof.faults;

export const VAULT_DIAGRAM: DiagramSectionData = {
	id: "vault",
	queryKey: "zones",
	views: [
		{ id: "lineage", label: "High-Level 5-Zone Lineage" },
		{ id: "examples", label: "Modeling Walkthrough" },
		{ id: "arch", label: "Engine Architecture" },
	],
	cleanFaultStatus:
		"PASS · Zero violations. Z0 -> Z1 -> Z2 -> Z3 Business Vault -> Z4 Info Mart verified in DuckDB.",
	colTraces: [
		{
			id: "all",
			label: "Show All Paths",
			summary:
				"Full Z0 -> Z4 lineage: cik, cusip, shares/market_value_usd, and Wave 2 contact_email.",
		},
		{
			id: "cik",
			label: "cik (Filer ID)",
			summary:
				"Z0: cik = 0001067983 -> Z1: filer_hk (SEC_13F) -> Z2: hub_filer + lnk_holding -> Z3: pit_holding_daily + brg_filer_exposure.",
		},
		{
			id: "cusip",
			label: "cusip (Issuer ID)",
			summary:
				"Z0: cusip = 037833100 -> Z1: issuer_hk (GLOBAL) -> Z2: hub_issuer + lnk_holding -> Z3: brg_filer_exposure -> Z4: vw_holdings_current.",
		},
		{
			id: "metrics",
			label: "shares + value (Metrics)",
			summary:
				"Z0: shares=300M, market_value_usd=$69B -> Z1: sat_hashdiff -> Z2: sat_holding_position -> Z3: bsat_holding_rules -> Z4: vw_holdings_current.",
		},
		{
			id: "pii",
			label: "contact_email (PII)",
			summary:
				"Z0: contact_email (Wave 2 steward) -> Z1: bypass core hashdiff -> Z2: sat_contact_pii (QUARANTINED from Z3/Z4!).",
		},
	],
	steps: [
		{
			id: "z0",
			index: 1,
			title: "1. Z0 Bronze · Land Raw Sources",
			shortDesc:
				"Preserve immutable source files and triage every column with zero unmapped drops.",
			plainSummary:
				"Raw columns (cik, cusip, holding_id, shares, market_value_usd, plus Wave 2 contact_email) land untouched in bronze.brz_sec_13f_holdings.",
			activeNodeIds: ["vlt-z0"],
			activeEdgeIds: ["vlt-e-z0-z1"],
			codeTag: "Z0 BRONZE",
			codeTitle: "DuckDB Sample-Row Proof: bronze.brz_sec_13f_holdings",
			codeSnippet:
				"bronze.brz_sec_13f_holdings:\n  holding_id       = 'HLD_BRK_001'\n  cik              = '0001067983'\n  cusip            = '037833100'\n  shares           = 300000000\n  market_value_usd = 69000000000\n  contact_email    = 'steward@example.com' (Wave 2)",
			sampleRows: [zones[0]?.rowPreview ?? {}],
			formalSpec: {
				summary:
					"V1 requires 100% column triage (MODELED, SYSTEM_METADATA, SYSTEM_SURROGATE_DROPPED, or OMITTED_INTENTIONALLY >= 15 chars).",
				ruleCodes: ["V1", "DV-COL-001"],
				whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
			},
		},
		{
			id: "z1",
			index: 2,
			title: "2. Z1 Staging · Normalize & Hash Keys",
			shortDesc:
				"Build deterministic byte-prefixed Hub Keys, Link Keys, and Satellite change hashes.",
			plainSummary:
				"staging.stg_sec_13f_holdings derives filer_hk (SEC_13F), issuer_hk (GLOBAL), lnk_hld_hk, and sat_hashdiff from raw keys.",
			activeNodeIds: ["vlt-z1"],
			activeEdgeIds: ["vlt-e-z1-z2"],
			codeTag: "Z1 STAGING",
			codeTitle: "DuckDB Sample-Row Proof: staging.stg_sec_13f_holdings",
			codeSnippet:
				"staging.stg_sec_13f_holdings:\n  cik          -> filer_hk     = UNHEX(SHA256('7:SEC_13F||10:0001067983'))\n  cusip        -> issuer_hk    = UNHEX(SHA256('6:GLOBAL||9:037833100'))\n  cik + cusip  -> lnk_hld_hk   = UNHEX(SHA256('7:SEC_13F||10:0001067983||6:GLOBAL||9:037833100'))\n  shares + val -> sat_hashdiff = UNHEX(SHA256('9:300000000||11:69000000000'))",
			sampleRows: [zones[1]?.rowPreview ?? {}],
			formalSpec: {
				summary:
					"Algorithm A.5 frames tokens as <utf8_octet_len>:<val> with '||', '-1:^^' / '-2:^^' sentinels, and UNHEX(SHA256(...)).",
				ruleCodes: ["Alg A.5", "UNHEX(REPEAT('00', 32))"],
				whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
			},
		},
		{
			id: "z2",
			index: 3,
			title: "3. Z2 Raw Vault · Hubs, Links & Satellites",
			shortDesc:
				"Separate unique keys, relationships, metrics history, and isolated PII tables.",
			plainSummary:
				"Natural keys feed hub_filer & hub_issuer, relationship hashes feed lnk_holding, metrics append to sat_holding_position, and contact_email routes solely to sat_contact_pii.",
			activeNodeIds: ["vlt-z2-hub", "vlt-z2-lnk", "vlt-z2-sat", "vlt-z2-pii"],
			activeEdgeIds: ["vlt-e-z2-z3"],
			codeTag: "Z2 RAW VAULT",
			codeTitle: "DuckDB Sample-Row Proof: Z2 Table Split from Staging",
			codeSnippet:
				"Z2 table mapping from staging:\n  filer_hk      -> hub_filer (cik='0001067983', bkcc='SEC_13F')\n  issuer_hk     -> hub_issuer (cusip='037833100', bkcc='GLOBAL')\n  lnk_hld_hk    -> lnk_holding (filer_hk, issuer_hk)\n  sat_hashdiff  -> sat_holding_position (shares, market_value_usd)\n  contact_email -> sat_contact_pii (QUARANTINED)",
			sampleRows: [zones[2]?.rowPreview ?? {}],
			formalSpec: {
				summary:
					"Enforces INV-05 (zero Hub descriptive columns), V2 key recipes, V3 immutability, and DV-AP-009 PII Satellite separation.",
				ruleCodes: ["INV-05", "V2", "V3", "DV-AP-009"],
				whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
			},
		},
		{
			id: "z3",
			index: 4,
			title: "4. Z3 Business Vault · PITs, Bridges & Rules",
			shortDesc:
				"Pre-compute snapshot PIT tables and custody policy alert flags cleanly.",
			plainSummary:
				"Business Vault adds performance indexes (pit_holding_daily), join bridges (brg_filer_exposure), and computed rules (bsat_holding_rules) without mutating Z2.",
			activeNodeIds: ["vlt-z3"],
			activeEdgeIds: ["vlt-e-z3-z4"],
			codeTag: "Z3 BUSINESS VAULT",
			codeTitle: "DuckDB Sample-Row Proof: PIT + Bridge + Computed BSat",
			codeSnippet:
				"Z3 Business Vault tables (derived from Z2 Raw Vault):\n  pit_holding_daily  (aligns hub_filer + hub_issuer + sat load_dts)\n  brg_filer_exposure (pre-joins Filer <-> Holding <-> Issuer)\n  bsat_holding_rules (weight_pct = 14.20%, esg_breach = FALSE)\n  -- sat_contact_pii strictly excluded from Z3",
			sampleRows: [zones[3]?.rowPreview ?? {}],
			formalSpec: {
				summary:
					"PIT and Bridge helpers inject Zero Keys and Ghost Rows safely for deterministic point-in-time joins.",
				ruleCodes: ["V3", "EVO-07", "Ghost Rows"],
				whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
			},
		},
		{
			id: "z4",
			index: 5,
			title: "5. Z4 Information Mart · Star-Like Views",
			shortDesc:
				"Expose BI-ready current holdings and stewardship alerts from verified Vault tables.",
			plainSummary:
				"Downstream analysts query vw_holdings_current and vw_stewardship_alerts in plain business columns—zero binary hash joins required.",
			activeNodeIds: ["vlt-z4"],
			activeEdgeIds: ["vlt-e-z4-proof"],
			codeTag: "Z4 INFO MART",
			codeTitle:
				"DuckDB Sample-Row Proof: information_mart.vw_holdings_current",
			codeSnippet:
				"SELECT filer_name, cusip, shares, weight_pct\nFROM information_mart.vw_holdings_current\nWHERE holding_id = 'HLD_BRK_001';\n-- Powered by Z3 pit_holding_daily + brg_filer_exposure + bsat_holding_rules",
			sampleRows: [zones[4]?.rowPreview ?? {}],
			formalSpec: {
				summary:
					"Compiles Z4 views across all 11 targets (8 SQL dialects, dbt/automate_dv, Iceberg, Parquet).",
				ruleCodes: ["Step 7 v7", "EVO-08"],
				whitepaperAnchor:
					"#5-10k-table-scale-memory-sample-row-proof-11-targets",
			},
		},
		{
			id: "proof",
			index: 6,
			title: "6. Verify & Prove · Symbolic + DuckDB Sandbox",
			shortDesc:
				"Catch structural mistakes statically and prove idempotency on real rows in memory.",
			plainSummary:
				"Every generated blueprint passes symbolic linters plus a real 2x re-run in :memory: DuckDB before SQL is emitted.",
			activeNodeIds: ["vlt-proof"],
			activeEdgeIds: [],
			codeTag: "CEGAR PROOF",
			codeTitle: "DuckDB Sample-Row Proof: 2x In-Memory Re-Run",
			codeSnippet:
				"duckdb :memory: sample proof (2x re-run):\n  Z0 -> Z1 -> Z2 -> Z3 -> Z4 linkage: VERIFIED\n  Run 1 == Run 2 counts (DELTA = 0) | PII in Z3/Z4: NONE",
			sampleRows: [sampleProof.duckdbProof],
			formalSpec: {
				summary:
					"Runs L1 codemods, V1/V1b–V5, V6 DuckDB checks (DV-DYN-001..015), V6b anti-patterns, 13 CON-* Lock-In Constraints, 6-pillar Model Score + PatchSimulator, and M-MAD V7/V8 critics.",
				ruleCodes: [
					"L1",
					"V1/V1b–V6b",
					"DV-DYN-001..015",
					"CON-*",
					"6-Pillar Score",
					"V7/V8",
				],
				whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
			},
		},
	],
	traces: [...VAULT_TRACES_A, ...VAULT_TRACES_B],
	components: [...VAULT_COMPONENTS_A, ...VAULT_COMPONENTS_B],
	faults: faults.slice(0, 3).map((f) => ({
		id: f.id,
		label: `Inject: ${f.title}`,
		ruleCode: f.ruleCode,
		targetOverlayId: `overlay-${f.id}`,
		symptom: f.failingRow,
		repaired: f.repairedRow,
		proofNote: f.proofMessage,
	})),
};

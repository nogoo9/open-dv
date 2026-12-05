import { DAY2_COMPONENTS_A } from "./day2-arch-cards";
import { DAY2_COMPONENTS_B } from "./day2-arch-cards-b";
import { DAY2_TRACES } from "./day2-traces-data";
import type { DiagramSectionData } from "./diagram-schema";
import publicAmSlice from "./fixtures/public-am-slice.json";
import sampleProof from "./fixtures/sample-proof-rows.json";

const waves = publicAmSlice.waves;
const lockFault = sampleProof.faults.find((f) => f.id === "v5-drop-locked-col");

export const DAY2_DIAGRAM: DiagramSectionData = {
	id: "day2",
	queryKey: "wave",
	views: [
		{ id: "waves", label: "High-Level Wave Progression" },
		{ id: "playbook", label: "Day-2 Change Playbook" },
		{ id: "arch", label: "Engine Architecture" },
	],
	cleanFaultStatus:
		"PASS · LOCK-W001 honored. Zero ALTER/DROP rewrites on sealed Wave 1 tables; Wave 2 & Wave 3 compile additively.",
	steps: [
		{
			id: "w1",
			index: 1,
			title: "Wave 1 · Core Holdings & Sealed Baseline",
			shortDesc:
				"Lock core Hub Keys and Satellites so historical queries stay reproducible.",
			plainSummary:
				"Establishes core Filer, Issuer, Holding Link, and Yield Satellites. Sealing Wave 1 records every Hub BK, Link signature, SAT_HASH_DIFF column list, and Iceberg field ID inside EvolutionLockSpec.",
			activeNodeIds: ["d2-w1"],
			activeEdgeIds: ["d2-e-w1-w2"],
			badges: ["LOCK-W001 SEALED", "BASELINE HOLDINGS DOMAIN"],
			tablePills: [
				"LOCKED hub_filer / hub_issuer",
				"LOCKED lnk_holding",
				"LOCKED sat_holding_position",
				"LOCKED vw_holdings_current",
			],
			codeTag: "WAVE 1 SQL",
			codeTitle: "V001__wave_1_baseline.sql (Sealed Behind LOCK-W001)",
			codeSnippet:
				"-- V001__wave_1_baseline.sql (sealed behind LOCK-W001)\nSELECT holding_id, ticker, shares FROM information_mart.vw_holdings_current;\n-- HLD_BRK_001 | AAPL | 300000000",
			sampleRows: waves[0]?.rows.slice(0, 2) ?? [],
			formalSpec: {
				summary:
					"Sealed Wave W001 freezes EvolutionLockSpec pins and monotonic IRField.field_id ordering.",
				ruleCodes: ["LOCK-W001", "EvolutionLockSpec"],
				whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
			},
		},
		{
			id: "w2",
			index: 2,
			title: "Wave 2 · ESG Proxy, Custody PDF & EXT Split",
			shortDesc:
				"Attach new ESG metrics and custody rules with zero rewrites to Wave 1.",
			plainSummary:
				"Adds StewardshipEngagementCase, quarantines steward emails into sat_stewardship_contact_pii (DV-AP-009), and puts new 13F columns into a companion EXT Satellite (epoch=2) without touching Wave 1.",
			activeNodeIds: ["d2-w1", "d2-w2"],
			activeEdgeIds: ["d2-e-w2-w3"],
			badges: ["LOCK-W001 PRESERVED", "0 ALTER IN-PLACE · CREATE ONLY (+W002)"],
			tablePills: [
				"LOCKED Wave 1 tables (0 changes)",
				"+W002 hub_stewardship_case & lnk_issuer_case",
				"+W002 sat_stewardship_contact_pii (isolated PII)",
				"+W002 sat_holding_ext_w2 (EXT companion, epoch=2)",
			],
			codeTag: "WAVE 2 SQL",
			codeTitle: "V002__wave_2_additive.sql (0 DROP, 0 Wave 1 Rewrites)",
			codeSnippet:
				"-- V002__wave_2_additive.sql (0 DROP, 0 Wave 1 rewrites)\nCREATE TABLE raw_vault.sat_stewardship_contact_pii (...);\nCREATE TABLE raw_vault.sat_holding_ext_w2 (...); -- epoch=2",
			sampleRows: waves[1]?.rows.slice(0, 2) ?? [],
			formalSpec: {
				summary:
					"EVO-01..02 attach additive Satellites; V5 locks Wave 1 Hubs/Links (0 ALTER IN-PLACE, 0 DROP).",
				ruleCodes: ["EVO-01", "EVO-02", "V5"],
				whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
			},
		},
		{
			id: "w3",
			index: 3,
			title: "Wave 3 · EU LEI Same-As & NAV Restatements",
			shortDesc:
				"Bridge EU LEI custody IDs and track restatements across applied_dts time.",
			plainSummary:
				"Resolves cross-region IDs via a Same-As Link (sal_issuer_lei) connecting US CUSIPs to European LEIs, widens lossless numeric precision where needed (EVO-04), and appends Nov 20 NAV 245.00 alongside Oct 20 216.28.",
			activeNodeIds: ["d2-w1", "d2-w2", "d2-w3"],
			activeEdgeIds: [],
			badges: [
				"LOCK-W001 + W002 PRESERVED",
				"0 ALTER IN-PLACE · +W003 MIGRATION",
			],
			tablePills: [
				"LOCKED Waves 1–2 (0 changes)",
				"+W003 sal_issuer_lei (CUSIP <-> EU LEI)",
				"+W003 sat_fund_nav (216.28 & 245.00 both kept)",
			],
			codeTag: "WAVE 3 SQL + TRACE",
			codeTitle: "V003__wave_3_additive.sql + Bi-Temporal NAV Trace",
			codeSnippet:
				"-- V003__wave_3_additive.sql + Bi-temporal trace:\nSELECT as_of_date, applied_dts, nav_per_share, restatement_reason\nFROM raw_vault.sat_fund_nav WHERE fund_code = 'AM-CORE-EQ';\n-- 2026-10-20 | 2026-10-20T18:00Z | 216.28 | INITIAL_CLOSE\n-- 2026-10-20 | 2026-11-20T09:30Z | 245.00 | DIVIDEND_RESTATE",
			sampleRows: waves[2]?.navRestatements ?? waves[2]?.rows ?? [],
			formalSpec: {
				summary:
					"Note: wave2_* public_am filenames host Wave 3 scenarios; EVO-03..08 guarantee additive Same-As Links and bi-temporal Satellites.",
				ruleCodes: ["EVO-03..08", "DV-EVO-001..008"],
				whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
			},
		},
	],
	traces: DAY2_TRACES,
	components: [...DAY2_COMPONENTS_A, ...DAY2_COMPONENTS_B],
	faults: [
		{
			id: "v5-drop-locked-col",
			label: "Try Mistake: Drop Sealed Column",
			ruleCode: lockFault?.ruleCode ?? "V5 / DV-EVO-006",
			targetOverlayId: "overlay-v5-drop-locked-col",
			symptom:
				lockFault?.failingRow ??
				"ALTER TABLE sat_holding_position DROP COLUMN shares",
			repaired:
				lockFault?.repairedRow ??
				"Create sat_holding_ext (epoch=2) while keeping W001 immutable",
			proofNote:
				lockFault?.proofMessage ??
				"Blocks destructive ALTER/DROP and appends an EXT companion.",
		},
		{
			id: "v5-mutate-bk",
			label: "Try Mistake: Overwrite Hub Key Column",
			ruleCode: "V5 / DV-EVO-003",
			targetOverlayId: "overlay-v5-mutate-bk",
			symptom:
				"Replace SEC cusip Hub Key in-place with EU lei_code on hub_issuer",
			repaired:
				"Add sal_issuer_lei Same-As Link bridging EU LEI to locked hub_issuer",
			proofNote:
				"DV-EVO-003 keeps Wave 1 Hub key digests immutable across new ID systems.",
		},
	],
};

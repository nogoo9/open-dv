import type { DiagramNodeTrace } from "./diagram-schema";

export const VAULT_TRACES_A: readonly DiagramNodeTrace[] = [
	{
		id: "trace-triage",
		label: "0. Column Triage",
		subtitle: "100% Accounting (0 Unresolved)",
		inputBadge: "GRAPH B != GRAPH A",
		inputTitle: "Physical columns not listed in conceptual Graph A",
		inputCode:
			"Physical Columns in Z0 Bronze (public_am):\n  - shares, investment_discretion (extra attrs on sec_13f_holdings)\n  - _ingested_at                  (ETL load timestamp)\n  - row_seq_id                    (auto-increment surrogate PK)\n  - legacy_scratch_flag           (deprecated vendor flag)\n  - esg_engagement_id             (new Wave 2 concept not in Graph A v1)",
		inputNote:
			"Graph A models business concepts, keys, and rules—not every physical column. Z0 Bronze preserves raw columns untouched while V1 enforces 100% triage.",
		logicBadge: "DV-COL-001 (V1)",
		logicTitle: "4 Valid Dispositions (0 UNRESOLVED Allowed)",
		logicSteps: [
			"MODELED: Descriptive columns land in Z2 Satellites; new entities also emit ontology_proposals (PENDING_STEWARD).",
			"SYSTEM_METADATA & SYSTEM_SURROGATE_DROPPED: Load timestamps stay in Z0/Z1 metadata, and meaningless surrogate PKs are dropped because Vault hashes natural keys.",
			"OMITTED_INTENTIONALLY: Allowed only with a written business rationale of >= 15 non-whitespace chars.",
		],
		outputBadge: "COLUMN_TRIAGE LEDGER",
		outputTitle: "Verified column_triage (0 UNRESOLVED)",
		outputCode:
			'col_name              | disposition              | target / rationale\n----------------------+--------------------------+-----------------------------------\nshares                | MODELED                  | sat_holding_position\ninvestment_discretion | MODELED                  | sat_holding_position + ref_*\n_ingested_at          | SYSTEM_METADATA          | Z0/Z1 load metadata\nrow_seq_id            | SYSTEM_SURROGATE_DROPPED | Hashed natural BK used instead\nlegacy_scratch_flag   | OMITTED_INTENTIONALLY    | "Deprecated vendor scratch flag"\nesg_engagement_id     | MODELED                  | hub_stewardship_case (+proposal)',
		gateNote:
			"Verified by V1 (DV-COL-001: 100% column accounting, 0 UNRESOLVED, >= 15-char rationale on omissions).",
		inputFragment:
			"sec_13f_holdings.csv columns -> holding_id, cik, cusip, ticker, shares, _ingested_at",
		logicRule:
			"Every column receives an explicit disposition so silent column drops fail Gate V1.",
		outputHandoff:
			"Prevents unmapped or silently discarded fields before Raw Vault design begins.",
		formalSpec: {
			summary:
				"DV-COL-001 requires >= 15 non-whitespace chars justification for OMITTED_INTENTIONALLY.",
			ruleCodes: ["DV-COL-001", "V1"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "trace-hub",
		label: "1. Hubs",
		subtitle: "hub_filer + hub_issuer (BKCC + Zero Keys)",
		inputBadge: "GRAPH A CONCEPTS",
		inputTitle: "Concept + business_key + KeyTierEnum -> Hub",
		inputCode:
			"Graph A Concepts:\n  InstitutionalFiler (key: filer_cik, TIER_3_LOCAL_SCOPED, BKCC: SEC_13F)\n  Issuer             (key: cusip, TIER_1_GLOBAL_STANDARD, BKCC: GLOBAL)\n\nRaw Sample Values:\n  sec_13f_holdings.cik   = '0001067983'\n  sec_13f_holdings.cusip = '037833100'",
		inputNote:
			"Every verified Concept in Graph A maps to a Hub holding only unique immutable business keys—never mutable columns like shares or names.",
		logicBadge: "INV-05 + BKCC",
		logicTitle: "How Open-DV Identifies & Builds Hubs",
		logicSteps: [
			"1 concept in Graph A -> 1 Hub table (separating filer_cik from issuer cusip so 0-overlap traps never collide).",
			"Attach BKCC ('GLOBAL' for TIER_1_GLOBAL_STANDARD; 'SEC_13F' for TIER_3_LOCAL_SCOPED) and hash using Alg A.5 (<len>:<val> joined by '||').",
			"Enforce INV-05 (zero descriptive attributes on a Hub) and seed Zero Keys (-1 Unknown 0x00.., -2 Error 0xff..).",
		],
		outputBadge: "Z2 RAW HUB",
		outputTitle: "raw_vault.hub_issuer (with Zero Keys)",
		outputCode:
			"issuer_hk           | cusip      | bkcc   | load_dts\n--------------------+------------+--------+---------------------\nUNHEX(SHA256(...))  | 037833100  | GLOBAL | 2026-10-20T18:00:00Z\n0x0000...00 (-1)    | UNKNOWN    | -1:^^  | 1900-01-01T00:00:00Z\n0xffff...ff (-2)    | ERROR      | -2:^^  | 1900-01-01T00:00:00Z",
		gateNote:
			"Verified by L1 (BKCC rules) + V2 (HUB_HK & Zero-Keys present) + V6 (2x DuckDB idempotency).",
		inputFragment:
			"filer_cik='0001067983' (SEC_13F) + cusip='037833100' (GLOBAL)",
		logicRule:
			"Hub stores only collision-scoped natural keys + Zero Keys (-1/-2) under INV-05.",
		outputHandoff: "Outputs immutable hub_filer and hub_issuer key spines.",
		formalSpec: {
			summary:
				"INV-05 bans descriptive attributes on Hubs; Alg A.5 prevents delimiter collisions.",
			ruleCodes: ["INV-05", "Alg A.5", "V2"],
			whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
		},
	},
	{
		id: "trace-link",
		label: "2. Links",
		subtitle: "lnk_holding (Bipartite Hub Join)",
		inputBadge: "GRAPH A RELATIONSHIP",
		inputTitle: "SecurityHolding (Filer <-> Issuer) -> Link",
		inputCode:
			"Graph A Relationship:\n  SecurityHolding: InstitutionalFiler <-> Issuer\n  Cardinality: MANY_TO_MANY\n  Grain: Filer + Issuer + holding_id\n\nSample Row:\n  HLD_BRK_001 | cik=0001067983 | cusip=037833100",
		inputNote:
			"Whenever a relationship connects two Hubs (or bridges identifiers via a Same-As Link), Data Vault models it as an immutable Link—never a direct Hub-to-Hub FK.",
		logicBadge: "BIPARTITE V1/V3",
		logicTitle: "How Open-DV Identifies & Builds Links",
		logicSteps: [
			"Every relationship in Graph A generates a Link (lnk_holding) storing hub foreign hash keys (filer_hk, issuer_hk).",
			"lnk_hld_hk hashes participating BKCC + natural business keys directly—never re-hashing surrogate Hub hashes.",
			"Gate V1 bans direct Hub-to-Hub edges; later waves attach Same-As Links (sal_issuer_lei) without altering existing tables.",
		],
		outputBadge: "Z2 RAW LINK",
		outputTitle: "raw_vault.lnk_holding (Immutable Association)",
		outputCode:
			"lnk_hld_hk          | filer_hk        | issuer_hk       | holding_id\n--------------------+-----------------+-----------------+------------\nSHA256('7:SEC_13F..')| SHA256(000106..)| SHA256(037833..)| HLD_BRK_001",
		gateNote:
			"Verified by V1 (bipartite DAG & Link bindings) + V3 (Hub-to-Link referential integrity).",
		inputFragment:
			"HLD_BRK_001 linking Filer cik='0001067983' and Issuer cusip='037833100'",
		logicRule:
			"Links store composite hashed natural keys so Hub-to-Hub shortcuts stay forbidden.",
		outputHandoff:
			"Synthesizes lnk_holding with deterministic FK integrity to hub_filer and hub_issuer.",
		formalSpec: {
			summary:
				"Bipartite DAG enforces Hub <-> Link <-> Hub boundaries across V1 and V3.",
			ruleCodes: ["V1", "V3", "Alg A.5"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
];

import type { DiagramNodeTrace } from "./diagram-schema";

export const ONTOLOGY_TRACES: readonly DiagramNodeTrace[] = [
	{
		id: "trace-filer",
		label: "InstitutionalFiler",
		subtitle: "Key: cik (BKCC = SEC_13F)",
		inputBadge: "STRUCTURED CSV",
		inputTitle: "sec_13f_holdings.csv (vs. sec_security_master.csv)",
		inputCode:
			"sec_13f_holdings.csv:\n  holding_id = HLD_BRK_001\n  cik        = 0001067983  <-- Berkshire Hathaway (Filer)\n  cusip      = 037833100\n\nsec_security_master.csv:\n  cik        = 0000320193  <-- Apple Inc. (Issuer)",
		inputNote:
			"Both files name the column 'cik', but the values represent two separate financial entities.",
		logicBadge: "AMBIGUOUS -> HOLD",
		logicTitle: "Overlap Check + FIBO Score + Clarification Hold",
		logicSteps: [
			"Local SourceProfile spots 0 shared values between 13f.cik and master.cik (pk_containment_overlap = 0.00).",
			"ground_columns marks 13f.cik AMBIGUOUS (0.61 fibo:InstitutionalFilerCIK vs 0.34 fibo:IssuerCIK).",
			"ask_domain_clarification asks the Steward once; Steward confirms splitting 13f.cik as InstitutionalFiler.",
			"Authority tier assigns TIER_3_LOCAL_SCOPED with BKCC = 'SEC_13F' to avoid cross-source collisions.",
		],
		outputBadge: "CONCEPT + ATTR",
		outputTitle: "Derived Entity: InstitutionalFiler",
		outputCode:
			'{\n  "concept_name": "InstitutionalFiler",\n  "key_authority_tier": "TIER_3_LOCAL_SCOPED",\n  "bkcc_default": "SEC_13F",\n  "attributes": [\n    { "name": "filer_cik", "is_business_key": true, "is_pii": false }\n  ],\n  "table_bindings": [{ "source_id": "src_sec_13f", "table_id": "sec_13f_holdings", "col_name": "cik", "attribute_name": "filer_cik" }],\n  "external_mappings": [{ "standard_uri": "fibo:InstitutionalFilerCIK", "confidence": "0.61" }]\n}',
		gateNote:
			"Diagram 2 Vault Handoff: becomes hub_filer (filer_hk hashed with SEC_13F collision prefix).",
		inputFragment:
			"sec_13f_holdings.csv -> cik='0001067983', investment_discretion='SOLE'",
		logicRule:
			"Scoped under InstitutionalFiler because filings identify asset managers, separated from Security Master issuer CIKs.",
		outputHandoff:
			"Outputs Hub Filer concept with SEC_13F collision prefix for downstream Hub Key hashing.",
		formalSpec: {
			summary:
				"TIER_3_LOCAL_SCOPED prevents merging manager CIKs with corporate issuer CIKs.",
			ruleCodes: ["BKCC", "TIER_3_LOCAL_SCOPED"],
			whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
		},
	},
	{
		id: "trace-issuer",
		label: "Issuer",
		subtitle: "Key: cusip + cik (BKCC = SEC_EDGAR)",
		inputBadge: "2 CSVs MERGED",
		inputTitle: "sec_13f_holdings.csv + sec_security_master.csv",
		inputCode:
			"sec_13f_holdings.csv:\n  cusip = 037833100 | ticker = AAPL | issuer_name = Apple Inc.\n\nsec_security_master.csv:\n  cik   = 0000320193 | ticker = AAPL | company_name = Apple Inc.",
		inputNote:
			"Attributes for the same public company live across two source tables under cusip, cik, and ticker.",
		logicBadge: "0.96 MATCH + DEDUPE",
		logicTitle: "Synonymous Attributes & Shared Keys Merged Into One Entity",
		logicSteps: [
			"Local SourceProfile detects 100% ticker overlap (AAPL) between holdings and security_master.",
			"ground_columns scores cusip at 0.96 MATCHED (fibo:CUSIP, receipt rcpt_cusip_9821) via format shape ALPHANUM_9.",
			"AP-11 synonym deduplication merges 'issuer_name' + 'company_name' into one canonical Issuer entity with two table_bindings.",
			"Zero manual SQL joins needed during modeling.",
		],
		outputBadge: "CONCEPT + 2 BINDINGS",
		outputTitle: "Derived Entity: Issuer",
		outputCode:
			'{\n  "concept_name": "Issuer",\n  "key_authority_tier": "TIER_1_GLOBAL_STANDARD",\n  "attributes": [\n    { "name": "cusip", "is_business_key": true },\n    { "name": "issuer_cik", "is_business_key": false },\n    { "name": "issuer_name", "is_business_key": false }\n  ],\n  "table_bindings": [\n    { "source_id": "src_sec_13f", "table_id": "sec_13f_holdings", "col_name": "cusip", "attribute_name": "cusip" },\n    { "source_id": "src_sec_master", "table_id": "sec_security_master", "col_name": "cik", "attribute_name": "issuer_cik" }\n  ]\n}',
		gateNote:
			"Diagram 2 Vault Handoff: becomes hub_issuer + descriptive Satellite rows.",
		inputFragment:
			"sec_security_master.csv -> ticker='AAPL', cik='0000320193', exchange='NASDAQ'",
		logicRule:
			"Global CUSIP key links market pricing and ESG scores cleanly across independent providers.",
		outputHandoff:
			"Outputs Hub Issuer concept bound to CUSIP and EDGAR CIK business keys.",
		formalSpec: {
			summary:
				"CUSIP uses TIER_1_GLOBAL_STANDARD ('GLOBAL' BKCC); issuer cik stays scoped to SEC_EDGAR.",
			ruleCodes: ["TIER_1_GLOBAL_STANDARD", "BKCC"],
			whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
		},
	},
	{
		id: "trace-case",
		label: "StewardshipEngagementCase",
		subtitle: "Policy Rule From Custody PDF",
		inputBadge: "UNSTRUCTURED DOCS",
		inputTitle:
			"am_stewardship_domain_notes.md + am_custody_and_voting_guide.pdf",
		inputCode:
			'[Page 1 quote from am_stewardship_domain_notes.md]:\n"Whenever an issuer triggers HARD_BREACH\n (carbon_intensity_tco2e_per_musd > 350.0),\n open a StewardshipEngagementCase identified by\n engagement_case_id (ENG-YYYY-NNNN)..."\n\n[Redacted]: contact_email -> <MASKED_PII>',
		inputNote:
			"This rule and entity exist only in Markdown/PDF policy prose in Wave 1 before the ESG Parquet feed arrives in Wave 2.",
		logicBadge: "DOC_SCAN + GATE V4",
		logicTitle: "Block Indexing + Soft Pooling + Exact Quote Verification",
		logicSteps: [
			"DocumentBlockIndex ('document_scan') strips repeating headers, masks PII (<MASKED_PII>), and pins canonical_text_sha256.",
			"Soft pooling scores intact blocks against cluster anchors; browse_documents (<= 4 calls) retrieves exact policy spans.",
			"Unified Gate V4 verifies verbatim quotes against the stored page hash with zero <MASKED_PII>, and flags contact_email: is_pii = true.",
			"Steward control ('--steward-control structural') stages checks 1-5 contradictions and approves policy edges cleanly.",
		],
		outputBadge: "DOC-ONLY + PII",
		outputTitle: "Derived Entity: StewardshipEngagementCase",
		outputCode:
			'{\n  "concept_name": "StewardshipEngagementCase",\n  "table_bindings": [],\n  "attributes": [\n    { "name": "engagement_case_id", "is_business_key": true, "is_pii": false },\n    { "name": "contact_email", "is_pii": true, "pii_category": "EMAIL" }\n  ],\n  "source_citations": [{ "doc_id": "notes.md", "page_number": 1, "verbatim_quote": "...> 350.0" }]\n}',
		gateNote:
			"Diagram 2 Vault Handoff: is_pii=true quarantines contact_email into sat_case_contact_pii.",
		inputFragment:
			"am_custody_and_voting_guide.pdf -> 'Escalate when Scope 1+2 intensity exceeds threshold.'",
		logicRule:
			"Exact page/section citation anchors derived proxy voting alerts to verifiable policy language.",
		outputHandoff:
			"Attaches verbatim policy provenance to Business Vault rule satellites.",
		formalSpec: {
			summary:
				"DocumentCitationRef pins PDF page bounding boxes verified by V4.",
			ruleCodes: ["DocumentCitationRef", "V4"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "trace-holding",
		label: "SecurityHolding",
		subtitle: "Links Filer & Issuer + Position History",
		inputBadge: "COMPOSITE ROW",
		inputTitle: "sec_13f_holdings.csv (Unit-of-Work Edge + Attrs + Enum)",
		inputCode:
			"holding_id            = HLD_BRK_001   (transaction grain)\ncik                   = 0001067983    (FK -> InstitutionalFiler)\ncusip                 = 037833100     (FK -> Issuer)\nshares                = 300000000     (link measurement)\nmarket_value_usd      = 69000000000   (link measurement)\ninvestment_discretion = SOLE          (repeated enum value)",
		inputNote:
			"Notice how a single spreadsheet row contains two entities, one relationship event, two numeric facts, and one reference code.",
		logicBadge: "EDGE + ATTR SPLIT",
		logicTitle: "How Relationships, Link Satellites & Reference Enums Split",
		logicSteps: [
			"Two business keys appearing together on each row (Filer CIK + Issuer CUSIP) infer a MANY_TO_MANY Unit-of-Work relationship (SecurityHolding).",
			"Facts that depend on the pair together (shares, market_value_usd) become link_attributes instead of sitting inside either Hub.",
			"Low-distinct categorical column (investment_discretion = SOLE/SHARED/NONE) is extracted as an OntologyEnumeration (not a noisy Satellite column).",
		],
		outputBadge: "RELATIONSHIP + ENUM",
		outputTitle: "Derived Relationship: SecurityHolding",
		outputCode:
			'{\n  "relationship_name": "SecurityHolding",\n  "from": "InstitutionalFiler", "to": "Issuer",\n  "cardinality": "MANY_TO_MANY", "target_link": "lnk_holding",\n  "link_attributes": [\n    { "name": "shares", "logical_type": "INT64" },\n    { "name": "market_value_usd", "logical_type": "DECIMAL" }\n  ],\n  "target_reference_table": "ref_investment_discretion",\n  "codes": { "SOLE": "Sole", "SHARED": "Shared", "NONE": "None" }\n}',
		gateNote:
			"Diagram 2 Vault Handoff: lnk_holding + sat_holding_position + Z0 ref_investment_discretion.",
		inputFragment:
			"sec_13f_holdings.csv -> holding_id='HLD_BRK_001', shares=300000000, market_value_usd=69000000000",
		logicRule:
			"Binds Filer Hub and Issuer Hub via a bipartite Link while routing quantitative metrics into a Satellite.",
		outputHandoff:
			"Synthesizes lnk_holding and sat_holding_position with full audit history.",
		formalSpec: {
			summary:
				"INV-05 prohibits descriptive attributes on Hubs; metrics map strictly to raw Satellites.",
			ruleCodes: ["INV-05", "V2"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
];

import type { DiagramSectionData, DomainModeSpec } from "./diagram-schema";
import publicAmSlice from "./fixtures/public-am-slice.json";
import { ONTOLOGY_COMPONENTS_A } from "./ontology-arch-cards";
import { ONTOLOGY_COMPONENTS_B } from "./ontology-arch-cards-b";
import { ONTOLOGY_TRACES } from "./ontology-traces-data";

const w1 = publicAmSlice.waves[0];
const w2 = publicAmSlice.waves[1];
const firstHolding = w1?.rows[0] ?? {};
const firstSecurity = w1?.securityRows?.[0] ?? {};
const firstEsg = w2?.rows[0] ?? {};

export const DOMAIN_MODES: readonly DomainModeSpec[] = [
	{
		id: "fibo",
		label: "5 Reference Packs + 6 DomainPacks",
		cliFlag: "--domain-mode fibo",
		summary:
			"Grounds columns offline via bundled JCS packs (FIBO, FHIR/OMOP, ISA-95/GS1, TMF SID, Schema.org) and 29 domain validators.",
	},
	{
		id: "glossary",
		label: "Enterprise Glossary Sidecar",
		cliFlag: "--domain-mode glossary --sidecar terms.yaml",
		summary:
			"Matches tables and PDFs against your YAML or Excel business glossary under a strict local 8 MiB file cap.",
	},
	{
		id: "arbitrary",
		label: "Any Custom Domain",
		cliFlag: "--domain-mode arbitrary",
		summary:
			"Auto-bootstraps a draft glossary from your files, pauses at a human Review Hold, and pins approved terms before modeling.",
	},
];

export const ONTOLOGY_DIAGRAM: DiagramSectionData = {
	id: "ontology",
	queryKey: "ontology",
	views: [
		{ id: "pipeline", label: "High-Level Data Flow" },
		{ id: "derivation", label: "Sample Derivation Flow" },
		{ id: "arch", label: "Engine Architecture" },
	],
	artifacts: [
		{
			id: "source_profile",
			label: "SourceProfile",
			badge: "LOCAL GRAPH B",
			title: "Concrete Artifact: Graph B SourceProfile JSON",
			code: '{\n  "source_id": "src_sec_13f",\n  "tables": [{\n    "table_name": "sec_13f_holdings",\n    "columns": [\n      { "col_name": "cik", "format_shape": "FIXED_DIGITS_10",\n        "sample_values": ["0001067983"] },\n      { "col_name": "cusip", "format_shape": "ALPHANUM_9",\n        "sample_values": ["037833100", "025816109"] },\n      { "col_name": "contact_email", "pii_tags": ["EMAIL"],\n        "sample_values": ["<MASKED_PII>"],\n        "shape_stats": { "pii_suppressed": true } }\n    ]\n  }],\n  "pk_containment_overlaps": [\n    { "from": "13f.ticker", "to": "master.ticker", "overlap": 1.00 },\n    { "from": "13f.cik",    "to": "master.cik",    "overlap": 0.00 }\n  ]\n}',
		},
		{
			id: "document_map",
			label: "DocumentBlockIndex",
			badge: "LOCAL DOCS GRAPH B",
			title: "Concrete Artifact: document_scan Index + Soft Pooling Packet",
			code: '// DocumentBlockIndex ("document_scan", no unapproved scans):\n{\n  "doc_id": "doc_stewardship_notes",\n  "filename": "am_stewardship_domain_notes.md",\n  "blocks_indexed": 4,\n  "cross_cutting_blocks": 1,\n  "pages": [{ "page_number": 1, "canonical_text_sha256": "a94f..." }]\n}\n\n// Soft-pooled packet (<= 48 KiB, browse_documents / ontology docs):\n{\n  "page_number": 1,\n  "pool_source": "direct_pool",\n  "masked_text": "When carbon_intensity > 350.0 (HARD_BREACH), open StewardshipEngagementCase (ENG-YYYY-NNNN) linking filer_cik to Issuer cik. Notify <MASKED_PII>."\n}',
		},
		{
			id: "grounding",
			label: "Grounding Match",
			badge: "MATCHER SCORES",
			title: "Concrete Artifact: ground_columns Confidence & Receipts",
			code: '{\n  "cusip": {\n    "status": "MATCHED",\n    "execution_mode_used": "symbolic_fast_path",\n    "choices": [{ "entry_id": "fibo:CUSIP", "confidence": { "point": 0.96 },\n      "grounding_receipt_id": "rcpt_cusip_9821" }]\n  },\n  "cik": {\n    "status": "AMBIGUOUS",\n    "review_reason": "competing_candidates",\n    "execution_mode_used": "agentic_reranked",\n    "choices": [\n      { "entry_id": "fibo:InstitutionalFilerCIK", "confidence": { "point": 0.61 } },\n      { "entry_id": "fibo:IssuerCIK",             "confidence": { "point": 0.34 } }\n    ]\n  }\n}',
		},
		{
			id: "aops",
			label: "Generated _AOps",
			badge: "TYPED DELTAS",
			title: "Concrete Artifact: Coordinator _AOps Proposal Batch",
			code: '[\n  { "op_type": "AddConcept", "concept_name": "InstitutionalFiler",\n    "key_authority_tier": "TIER_3_LOCAL_SCOPED", "bkcc_default": "SEC_13F" },\n  { "op_type": "AddTableBinding", "concept_uri": "ont:Issuer",\n    "binding": { "source_id": "src_sec_13f", "table_id": "sec_13f_holdings", "col_name": "cusip" } },\n  { "op_type": "AddExternalMapping", "concept_uri": "ont:Issuer",\n    "standard_uri": "fibo:CUSIP", "grounding_receipt_id": "rcpt_cusip_9821" },\n  { "op_type": "AddSourceCitation", "concept_uri": "ont:StewardshipEngagementCase",\n    "citation": { "doc_id": "doc_stewardship_notes", "page_number": 1, "verbatim_quote": "carbon_intensity_tco2e_per_musd > 350.0" } }\n]',
		},
		{
			id: "graph_a",
			label: "Verified Graph A",
			badge: "SEALED CONTRACT",
			title: "Concrete Artifact: Committed GraphAOntology (SHA-256 JCS)",
			code: '{\n  "ontology_version": "1.0.0",\n  "concepts": [\n    { "concept_name": "InstitutionalFiler", "key_authority_tier": "TIER_3_LOCAL_SCOPED",\n      "bkcc_default": "SEC_13F",\n      "table_bindings": [{ "source_id": "src_sec_13f", "table_id": "sec_13f_holdings", "col_name": "cik", "attribute_name": "filer_cik" }] },\n    { "concept_name": "Issuer", "key_authority_tier": "TIER_1_GLOBAL_STANDARD",\n      "table_bindings": [{ "source_id": "src_sec_13f", "table_id": "sec_13f_holdings", "col_name": "cusip", "attribute_name": "cusip" }] },\n    { "concept_name": "StewardshipEngagementCase", "table_bindings": [],\n      "attributes": [{ "name": "contact_email", "is_pii": true }],\n      "source_citations": [{ "doc_id": "doc_stewardship_notes", "page_number": 1, "verbatim_quote": "carbon_intensity_tco2e_per_musd > 350.0" }] }\n  ],\n  "relationships": [{ "relationship_name": "SecurityHolding", "target_link": "lnk_holding", "cardinality": "MANY_TO_MANY" }],\n  "enumerations": [{ "enumeration_name": "InvestmentDiscretion", "target_reference_table": "ref_investment_discretion" }]\n}',
		},
	],
	steps: [
		{
			id: "ingest",
			index: 1,
			track: "tables",
			defaultArtifact: "source_profile",
			title: "1. Attach Tables & Policy Docs",
			shortDesc:
				"Read CSV/Parquet schemas and PDF/Markdown rules without moving raw production data.",
			plainSummary:
				"Attach holdings tables, security masters, and custody voting guides together so numeric keys and written definitions share one workspace.",
			activeNodeIds: ["ont-n-src-tbl", "ont-n-src-doc"],
			activeEdgeIds: ["ont-e-src-profile", "ont-e-src-parse"],
			sampleRows: [firstHolding, firstSecurity],
			formalSpec: {
				summary:
					"ConnectorAdapter profiles CSV/Parquet/DuckDB/SQLite/XLSX/Databricks UC while liteparse builds page text views offline.",
				ruleCodes: ["SourceProfile", "DocumentMap", "PageTextView"],
				whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
			},
		},
		{
			id: "profile",
			index: 2,
			track: "docs",
			defaultArtifact: "document_map",
			title: "2. Mask PII, Index Blocks & Profile",
			shortDesc:
				"Detect column overlaps, run deterministic document_scan, and index OCR pages safely.",
			plainSummary:
				"Local scanners measure value overlap, strip repeating headers, split chat speakers, and mask emails before any agent inspects metadata.",
			activeNodeIds: ["ont-n-profile", "ont-n-parse"],
			activeEdgeIds: ["ont-e-profile-scout", "ont-e-parse-scout"],
			sampleRows: [firstEsg],
			formalSpec: {
				summary:
					"Pre-masking builds Graph B with <MASKED_PII> tokens, shape digests, and page-level OCR consent gates.",
				ruleCodes: ["Graph B", "FR-INT-02", "approved_scan_pages"],
				whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
			},
		},
		{
			id: "ground",
			index: 3,
			track: "merged",
			defaultArtifact: "grounding",
			title: "3. Ground Columns & Soft-Pooled Blocks",
			shortDesc:
				"Score FIBO matches, pool document blocks around cluster anchors, and flag ambiguous cik columns.",
			plainSummary:
				"Clear keys like cusip bind to standard concepts with receipts, soft pooling links relevant PDF blocks, and ambiguous cik columns pause for review.",
			activeNodeIds: ["ont-n-ground"],
			activeEdgeIds: ["ont-e-scout-ground", "ont-e-ground-hold"],
			sampleRows: [
				{
					column: "holdings.cik",
					role_candidate: "InstitutionalFiler",
					score: 0.61,
				},
				{
					column: "security_master.cik",
					role_candidate: "Issuer",
					score: 0.59,
				},
			],
			formalSpec: {
				summary:
					"ground_columns binds >= 0.65 matches with grounding_receipt_id and KeyTierEnum; ground_documents extracts verbatim citations.",
				ruleCodes: [
					"TIER_1_GLOBAL_STANDARD",
					"TIER_3_LOCAL_SCOPED",
					"Alg A.9b",
				],
				whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
			},
		},
		{
			id: "hold",
			index: 4,
			track: "merged",
			defaultArtifact: "aops",
			title: "4. Resolve Ambiguity via Human Hold",
			shortDesc:
				"Pause automatically so a human disambiguates Filer CIK vs Issuer CIK cleanly.",
			plainSummary:
				"When two files reuse the column name cik for different entities, Open-DV pauses for a single human decision instead of guessing.",
			activeNodeIds: ["ont-n-hold"],
			activeEdgeIds: ["ont-e-hold-commit"],
			sampleRows: [
				{
					cik: "0001067983",
					entity: "InstitutionalFiler (Berkshire)",
					bkcc: "SEC_13F",
				},
				{ cik: "0000320193", entity: "Issuer (Apple Inc.)", bkcc: "SEC_EDGAR" },
			],
			formalSpec: {
				summary:
					"Coordinator issues ask_domain_clarification hold and emits typed OntologyDelta (_AOps) proposals.",
				ruleCodes: ["_AOps", "OntologyDelta", "S6-05 Hold"],
				whitepaperAnchor: "#2-three-tier-key-authority-bkcc-resolution",
			},
		},
		{
			id: "commit",
			index: 5,
			track: "merged",
			defaultArtifact: "graph_a",
			title: "5. Lock Verified Concept Map",
			shortDesc:
				"Freeze canonical entities, relationships, and policy citations with SHA-256 digests.",
			plainSummary:
				"The server commits an immutable business concept map with zero raw SQL yet, ready to hand directly into Data Vault synthesis.",
			activeNodeIds: ["ont-n-graph-a"],
			activeEdgeIds: ["ont-e-commit-vault"],
			sampleRows: [
				{
					concept: "InstitutionalFiler",
					key: "cik (SEC_13F)",
					tier: "TIER_3_LOCAL_SCOPED",
				},
				{
					concept: "SecurityHolding",
					key: "holding_id",
					tier: "TIER_2_ENTERPRISE_SOR",
				},
			],
			formalSpec: {
				summary:
					"Server validates optimistic base_sha256 concurrency and writes canonical JCS GraphAOntology revision.",
				ruleCodes: ["Graph A", "sha256_jcs", "If-Match"],
				whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
			},
		},
	],
	traces: ONTOLOGY_TRACES,
	components: [...ONTOLOGY_COMPONENTS_A, ...ONTOLOGY_COMPONENTS_B],
};

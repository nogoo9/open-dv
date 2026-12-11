import type { EngineComponentCard } from "./diagram-schema";

export const ONTOLOGY_COMPONENTS_A: readonly EngineComponentCard[] = [
	{
		id: "comp-table-scanner",
		index: 1,
		plainName: "1. Table Scanner",
		modulePath: "src/opendv/sources/ (adapters.py, profiler.py, pii.py)",
		layerBadge: "LOCAL SCANNER",
		summary:
			"Think of a local privacy-first database inspector: it reads column stats and value overlaps on your machine without calling an AI model.",
		responsibilities: [
			"Connects to 6 structured formats (CSV, Parquet, DuckDB, SQLite, Excel, Databricks UC) and computes types, null rates, and distinct counts.",
			"Measures whether columns across two files share values (e.g. spotting 0% overlap between Filer cik and Issuer cik).",
			"Flags and masks emails, SSNs, and names locally as <MASKED_PII> before any cloud prompt sees the profile.",
		],
		guardrail:
			"Guardrail: Zero AI network calls—and raw sensitive values are never shipped unredacted to an LLM.",
		exBadge: "STRUCTURED SCAN",
		exInLabel: "INPUT: 13F Holdings CSV + Security Master CSV",
		exInText:
			"13f.cik    = 0001067983 (Berkshire)\nmaster.cik = 0000320193 (Apple)\nemail      = 'steward@example.com' (Wave 2)",
		exAction: "↓ Profiles shapes, overlaps & PII locally",
		exOutLabel: "OUTPUT: Graph B SourceProfile JSON",
		exOutText:
			"13f.cik vs master.cik overlap = 0.00 (0 shared!)\ncusip uniqueness = 0.99 (primary key candidate)\ncontact_email = is_pii: true (<MASKED_PII>)",
		outBadge: "TO AI SCOUTS",
		roleAndGuardrail:
			"Profiles CSV, Parquet, DuckDB, SQLite, XLSX, and Databricks UC schemas while checking overlaps and masking PII locally.",
		exampleInput: "sec_13f_holdings.csv + sec_security_master.csv",
		exampleAction: "Measures pk_containment_overlaps (0.00 between cik cols)",
		exampleOutput: "Graph B SourceProfile JSON with <MASKED_PII>",
		passPath:
			"Produces the safe local SourceProfile so Scouts (Comp 3) and FIBO Matcher (Comp 4) know column relationships.",
		problemPath:
			"If unredacted PII slips into outbound context or a binary source is missing, UNREDACTED_SCAN_BLOCKED halts the run.",
		techNote:
			"Under the hood: Graph B SourceProfile, pk_containment_overlap, pii.py regex/header scanner (Layer 2).",
		formalSpec: {
			summary:
				"Generates Graph B structural digests offline with bounded sampling and FR-INT-02 masking.",
			ruleCodes: ["ConnectorAdapter", "SourceProfile", "FR-INT-02"],
			whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
		},
	},
	{
		id: "comp-doc-scanner",
		index: 2,
		plainName: "2. Document Scanner",
		modulePath: "src/opendv/parsing/ (_engine.py via liteparse + Pillow)",
		layerBadge: "LOCAL PDF PARSER",
		summary:
			"Think of a local PDF-to-indexed-text extractor: it splits manuals into searchable pages with bounding boxes and privacy redaction.",
		responsibilities: [
			"Extracts clean page text, DocumentBlockIndex headings, and repeating header/footer exclusions using liteparse and Pillow.",
			"Detects scanned or image-only PDF pages early for local Tesseract OCR (OcrPageReceipt) instead of silently dropping rules.",
			"Masks emails, Mod-97 IBANs, and chat speakers locally while keeping exact PageSlice offsets for Gate V4 citation checks.",
		],
		guardrail:
			"Guardrail: Runs locally with zero cloud OCR leakage unless the human explicitly approves scanned-page OCR.",
		exBadge: "UNSTRUCTURED SCAN",
		exInLabel: "INPUT: am_custody_and_voting_guide.pdf (Page 4) + Notes MD",
		exInText:
			"PDF text: 'Holdings with carbon_intensity > 350.0 require\n  StewardshipEngagementCase (ENG-YYYY-NNNN).'\nFooter contact: 'steward@example.com'",
		exAction: "↓ Parses pages, checks density & masks PII",
		exOutLabel: "OUTPUT: Indexed DocumentMap + Redacted Pages",
		exOutText:
			"doc_id: custody_guide | page 4 (native text OK)\nsections: ['4.2 ESG Escalation Thresholds']\nfooter: 'Contact: <MASKED_PII>' (safe for Scouts)",
		outBadge: "SAFE TEXT READY",
		roleAndGuardrail:
			"Turns custody PDFs and domain notes into indexed DocumentMap pages without leaking scanned images unapproved.",
		exampleInput: "am_custody_and_voting_guide.pdf + domain notes",
		exampleAction: "Builds DocumentMap + redacted PageTextView",
		exampleOutput: "Indexed pages + approved_scan_pages consent state",
		passPath:
			"Hands soft-pooled DocumentBlockIndex packets to Scouts (Comp 3) and exact PageSlice hashes for Gate V4 checks (Comp 6).",
		problemPath:
			"Scanned/low-density PDF pages pause with 'Scanned document pages awaiting approval' before OCR runs.",
		techNote:
			"Under the hood: DocumentMap, PageTextView, liteparse + Pillow, redaction.py (Layer 2).",
		formalSpec: {
			summary:
				"Extracts canonical text and page bounding boxes deterministically before agent discovery.",
			ruleCodes: ["DocumentMap", "PageTextView", "approved_scan_pages"],
			whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
		},
	},
	{
		id: "comp-scouts",
		index: 3,
		plainName: "3. Read-Only Scouts",
		modulePath: "src/opendv/agents/packs/ (*-scout)",
		layerBadge: "READ-ONLY AI",
		summary:
			"Think of specialized research interns who read and bookmark evidence across wide schemas and PDFs—but cannot touch your final dictionary.",
		responsibilities: [
			"table-cluster-scout groups wide tables into domain clusters (e.g. Holdings vs Reference Rates) and flags candidate business keys.",
			"page-range-scout queries bounded soft-pooled DocumentBlockIndex blocks (browse_documents <= 4 calls) to locate rules.",
			"Returns short, cited pointers so the Coordinator never wastes context or hallucinates from skipped pages.",
		],
		guardrail:
			"Guardrail: Strictly read-only—Scouts have zero write tools and cannot modify Graph A directly.",
		exBadge: "SCOUT FINDINGS",
		exInLabel: "INPUT: Masked SourceProfile + DocumentMap Headings",
		exInText:
			"Tables: sec_13f_holdings, sec_security_master, fred_rates\nDoc index: 18-page PDF + domain notes Markdown",
		exAction: "↓ Clusters tables & pinpoints PDF page 4",
		exOutLabel: "OUTPUT: Read-Only Clusters & Page Pointers",
		exOutText:
			"cluster_holdings: [sec_13f_holdings, sec_security_master]\ncandidates: cik (ambiguity alert!), cusip, holding_id\npdf_hits: custody_guide p.4 ('carbon_intensity > 350.0')",
		outBadge: "TO MATCHER",
		roleAndGuardrail:
			"Inspects only masked schemas and page views; holds zero write permissions onto Graph A or source storage.",
		exampleInput: "Graph B cluster + PageTextView headings",
		exampleAction: "Identifies candidate entity keys & policy page ranges",
		exampleOutput: "Structured candidate role proposals + page pointers",
		passPath:
			"Delivers clean table clusters and exact PDF page ranges to FIBO Matcher (Comp 4) and Coordinator (Comp 5).",
		problemPath:
			"Because Scouts cannot write to Graph A, even an over-eager guess cannot inject an ungrounded concept.",
		techNote:
			"Under the hood: read-only Scout subagents, table-cluster-scout, page-range-scout (Layer 3).",
		formalSpec: {
			summary:
				"Read-only subagent workers prevent raw production values from entering LLM context.",
			ruleCodes: ["table-cluster-scout", "page-range-scout", "Graph B"],
			whitepaperAnchor: "#1-three-graph-separation-5-layer-downward-dag",
		},
	},
];

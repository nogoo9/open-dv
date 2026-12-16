export interface TermGlossaryEntry {
	title: string;
	hint: string;
}

export const TERM_GLOSSARY = {
	wave: {
		title: "Release Wave",
		hint: "A versioned snapshot of your project (sources, concepts, and Vault model). While OPEN you can edit freely; once SEALED it is locked, and new data starts Wave N+1.",
	},
	ontology: {
		title: "Ontology (Business Concepts)",
		hint: "Your project's plain-English map of business concepts (like Customer or Trade), their attributes, relationships, and how they connect to source tables.",
	},
	genesis: {
		title: "Genesis v0.0.0",
		hint: "The blank starting revision (v0.0.0) before your first set of business concepts is committed.",
	},
	vault_ir: {
		title: "Vault IR (Intermediate Representation)",
		hint: "The verified blueprint of Data Vault tables (Hubs, Links, Satellites, Views) before it is compiled into SQL or dbt.",
	},
	stale_wave: {
		title: "Stale Wave",
		hint: "Upstream sources, concepts, or modeling decisions changed after the last Vault build. Rebuild the Vault so verification and SQL match your latest changes.",
	},
	domain_mode: {
		title: "Domain Grounding Mode",
		hint: "How Stage 2 grounds business concepts: FIBO matches against the built-in financial standard; Enterprise Glossary boots a custom term list first; Arbitrary Cold Start infers concepts purely from your attached files.",
	},
	project_lease: {
		title: "Project Lease",
		hint: "A temporary lock held while an AI discovery or Vault build job is running so edits cannot collide mid-run.",
	},
	business_context_hints: {
		title: "Business Context Hints",
		hint: "Short plain-English notes about your domain, naming conventions, or rules that guide AI concept discovery (checked to keep PII out).",
	},
	table_binding: {
		title: "Table Binding",
		hint: "A link mapping a physical column in one of your attached source tables (e.g. customers.cust_id) to a business concept or attribute in your ontology.",
	},
	column_coverage: {
		title: "Column Coverage",
		hint: "Tracks every column across all attached tables so nothing is silently dropped: each column must be mapped to a concept or explicitly excluded with a reason.",
	},
	grounding: {
		title: "Concept Grounding",
		hint: "Evidence linking an AI-proposed concept back to a reference standard (like FIBO), your Enterprise Glossary, or your actual source tables and documents.",
	},
	bm25: {
		title: "BM25 Score",
		hint: "A text-relevance score measuring how closely a concept's name and definition match a reference standard term (higher means closer match).",
	},
	fibo: {
		title: "FIBO (Financial Industry Business Ontology)",
		hint: "An open industry-standard dictionary of banking, investment, and legal-entity concepts bundled offline with Open-DV.",
	},
	bkcc: {
		title: "Collision Scope (BKCC)",
		hint: "Business Key Collision Code — a short source tag added to a business key when two systems reuse the same IDs (e.g. CRM #100 vs ERP #100) so records never collide.",
	},
	key_tier: {
		title: "Key Tier",
		hint: "Rates how durable and universal a concept's business key is: Global Standard (e.g. ISIN/LEI), Enterprise System-of-Record, or Local/Surrogate.",
	},
	staged_ops: {
		title: "Staged Operations",
		hint: "Proposed edits queued by AI discovery or your actions that are not permanent yet. Click Validate & Save to commit them into a new ontology revision.",
	},
	steward_exclusion: {
		title: "Steward Exclusion",
		hint: "A column you intentionally leave out of the business model (such as ETL timestamps or technical row IDs) with a recorded reason.",
	},
	holds_and_glossary: {
		title: "Draft Glossary & Holds",
		hint: "Checkpoints where the AI pauses to ask you to clarify ambiguous columns or approve a draft Enterprise Glossary before continuing.",
	},
	build_policy: {
		title: "Build Policy",
		hint: "Controls how strictly and how many repair loops (CEGAR) the Vault builder runs: Balanced is standard; Strict blocks all anti-patterns; Fast runs fewer retries; Symbolic Only skips live data checks.",
	},
	zones: {
		title: "Zones (Z0–Z4)",
		hint: "Data Vault pipeline layers: Z0 Reference/Raw codes, Z1 Staging (hashing & prep), Z2 Raw Vault (Hubs, Links, Satellites), Z3 Business Vault (PIT & Bridge tables), and Z4 Mart Views (vw_* for analytics).",
	},
	dv_roles: {
		title: "Data Vault Roles",
		hint: "Core Data Vault 2.0 table types: Hub (unique business keys), Link (relationships between Hubs), Satellite (descriptive attributes & history), SAL (Same-As Link for matching IDs), PIT (Point-in-Time lookup), and Ref (code table).",
	},
	scorecard_gates: {
		title: "Quality Gates (V1–V6b)",
		hint: "Automated Data Vault quality gates checking schema structure, key rules, lineage, anti-patterns, and sample-row proofs. Waivable rules can be overridden with a written rationale.",
	},
	horizon_review: {
		title: "Horizon Review (V8)",
		hint: "Tier-B V8 check that tests whether your current Vault design can safely absorb likely future business changes without breaking existing tables.",
	},
	lock_in_constraints: {
		title: "Lock-In Constraints",
		hint: "Strict structural or architectural constraints that prevent breaking schema drifts or invalid relationships across vault waves.",
	},
	model_score: {
		title: "Model Quality Score",
		hint: "A 0–100 advisory health rating (Grades A–F) combining six weighted Data Vault pillars. Higher scores mean fewer structural risks, safer future changes, and stronger automated proofs. Any unwaived Blocker caps the score at 74.",
	},
	pillar_structural_purity: {
		title: "Structural Purity (25%)",
		hint: "Measures how cleanly core business IDs (Hubs), relationships (Links), and descriptions (Satellites) stay separated so tables are easy to join and never need expensive rewrites.",
	},
	pillar_evolution: {
		title: "Evolution (25%)",
		hint: "Measures how safely the warehouse absorbs new data sources and changing business rules without breaking existing tables—driven by durable business keys and non-breaking extensions.",
	},
	pillar_auditability: {
		title: "Auditability (15%)",
		hint: "Measures whether full history, source lineage, and load timestamps are preserved across Satellites and Reference tables for compliance, debugging, and reproducing past reports.",
	},
	pillar_volatility_privacy: {
		title: "Volatility & Privacy (15%)",
		hint: "Measures whether fast-changing attributes and sensitive personal data (PII) sit in dedicated Satellites so updates stay fast and privacy masking or deletion stays simple.",
	},
	pillar_temporal_query: {
		title: "Temporal & Query (10%)",
		hint: 'Measures how well the model supports accurate point-in-time ("as-of") reporting and fast BI queries without slow multi-table join fan-outs.',
	},
	pillar_verification: {
		title: "Verification (10%)",
		hint: "Vault-wide automated proof score combining symbolic design checks (70%), DuckDB sample-row SQL proofs (20%), and Horizon V8 future-change review (10%).",
	},
	evo_guarantees: {
		title: "Safe Evolution Guarantees (EVO-01..08)",
		hint: "Built-in Data Vault evolution patterns that safely absorb additive schema changes in future waves without rewriting historical tables.",
	},
	sample_row_proof: {
		title: "Sample-Row Proof",
		hint: "Runs your generated Vault SQL in an isolated in-memory DuckDB database on a small masked data slice to prove joins, keys, and views work on real rows.",
	},
	zero_keys_and_ghosts: {
		title: "Zero-Keys (-1 / -2) & Ghost Seeds",
		hint: "Standard Data Vault placeholder rows: -1 (Unknown) and -2 (Error) handle missing or invalid keys cleanly without NULL joins; Ghost records ensure outer joins never drop rows.",
	},
	multi_source_hub: {
		title: "Multi-Source Hub Strategy",
		hint: "Choose whether multiple sources sharing the same business key load into one Unified Hub, or into separate Companion Hubs linked by a Same-As Link (SAL).",
	},
	low_cardinality: {
		title: "Low-Cardinality Strategy",
		hint: "Decide whether small code/lookup columns (like currency or status codes) become standalone Z0 Reference Tables or stay inside a Satellite.",
	},
	link_cardinality: {
		title: "Link Cardinality",
		hint: "Standard Links + Multi-Active Satellites (MAS) handle repeating child records flexibly; Transactional Links store immutable event rows directly.",
	},
	esat: {
		title: "Effectivity Satellite (ESAT)",
		hint: "Tracks when a relationship in a Link starts and ends over time (useful when assignments or ownership change).",
	},
	surrogate_key_policy: {
		title: "Surrogate Key Policy",
		hint: "Controls whether system-generated integer IDs are rejected when a true natural business key exists, or allowed with a BKCC collision scope.",
	},
	v6b_blocks: {
		title: "V6b Anti-Pattern Blocks",
		hint: "Specific Data Vault anti-pattern rules (DV-AP-001..012) enforced during V6 verification. Strict policy locks all of them on.",
	},
	prompt_budget: {
		title: "Decision Prompt Budget",
		hint: "Token cap for active Steward modeling decisions injected into the AI builder prompt so instructions stay focused and within context limits.",
	},
	verify_runtime: {
		title: "Verify Runtime",
		hint: "When checked, Open-DV executes the compiled SQL against an embedded engine (like DuckDB) during compilation to verify runtime execution, not just syntax.",
	},
	verification_tier: {
		title: "Verification Tiers (RUNTIME vs CONTRACT)",
		hint: "RUNTIME targets are executed end-to-end against a real engine; CONTRACT targets are validated structurally against dialect SQL/dbt rules.",
	},
	materialize_target: {
		title: "Materialize Target",
		hint: "Applies the compiled DDL and loads data into the selected local target (such as Local DuckDB) so you can immediately run SQL queries against it.",
	},
	seal_wave: {
		title: "Seal Wave",
		hint: "Locks the current wave as an immutable release snapshot. Future source attachments or ontology edits will automatically start Wave N+1.",
	},
	opendv_bundle: {
		title: "Portable .opendv.zip Bundle",
		hint: "A portable archive containing your project's ontology, Vault IR, decisions, and optional source snapshots for sharing or backup.",
	},
} as const satisfies Record<string, TermGlossaryEntry>;

export type TermKey = keyof typeof TERM_GLOSSARY;

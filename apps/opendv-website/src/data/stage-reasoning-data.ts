export interface StageTraceRow {
	readonly signal: string;
	readonly before: string;
	readonly after: string;
}

export interface StageReasoningSpec {
	readonly id: string;
	readonly tabLabel: string;
	readonly heading: string;
	readonly modeLabel: string;
	readonly modeTone: "empirical" | "llm" | "symbolic" | "advisory";
	readonly rules: readonly string[];
	readonly whatHappens: string;
	readonly whyHere: string;
	readonly whyNotElsewhere: string;
	readonly sourceModules: readonly string[];
	readonly traceRows: readonly StageTraceRow[];
}

export const STAGES: readonly StageReasoningSpec[] = [
	{
		id: "profile",
		tabLabel: "1. Profile & Privacy",
		heading: "Stage 1 · Local Data Profiling & Fail-Closed Privacy Fence",
		modeLabel: "Deterministic + Empirical",
		modeTone: "empirical",
		rules: [
			"Column Shape Stats",
			"Key & Join Discovery",
			"29 Format Validators",
			"PII Masking (FR-INT-02)",
		],
		whatHappens:
			"Scans raw tables locally before any LLM call: measures null ratios, distinct counts, auto-increment IDs, cross-table foreign keys, and standard identifier formats (LEI, ISIN, IBAN, SSN), while scrubbing personal data behind <MASKED_PII>.",
		whyHere:
			"Only raw table scans know real null ratios, foreign-key overlaps, and sensitive values. Privacy boundaries must close before the first outbound prompt.",
		whyNotElsewhere:
			"Waiting until Stage 3 leaks personal emails to external LLMs, and weak key guesses later misclassify auto-increment row numbers.",
		sourceModules: [
			"src/opendv/sources/containment.py",
			"src/opendv/grounding/structured/profiler.py",
			"src/opendv/grounding/kernel/pii_core.py",
		],
		traceRows: [
			{
				signal: "crm_accounts.email",
				before: "alice@example.com (raw text)",
				after: "Tagged is_pii=True; scrubbed to '<MASKED_PII>'",
			},
			{
				signal: "credit_limit",
				before: "INTEGER (32-bit in ERP)",
				after: "Typed INTEGER; cleared privacy filter",
			},
			{
				signal: "partner_orders.partner_id",
				before: "42% NULL rows in source table",
				after: "Recorded null_ratio=0.42 as optional relationship",
			},
		],
	},
	{
		id: "ontology",
		tabLabel: "2. Business Meaning",
		heading: "Stage 2 · Calibrated Concept Mapping & Steward Holds",
		modeLabel: "Neuro-Symbolic + Steward Hold",
		modeTone: "llm",
		rules: [
			"Conformal Scoring (τ)",
			"Document Span Citations",
			"CON-HUB-002 Key Hint",
			"CAS SHA-256 Commits",
		],
		whatHappens:
			"Maps profiled columns and exact policy PDF quotes to business concepts via typed JSON deltas and concurrency locks. Surfaces external standard IDs next to internal primary keys (CON-HUB-002) via Captain Hold so a human confirms join intent.",
		whyHere:
			"Knowing whether external systems will join on lei_code is a business question, not a statistical property of existing rows.",
		whyNotElsewhere:
			"Auto-promoting a 78%-populated LEI inside compiler pass L1 breaks primary-key uniqueness; waiting until Stage 3C leaves avoidable crosswalk debt.",
		sourceModules: [
			"src/opendv/grounding/structured/engine.py",
			"src/opendv/grounding/unstructured/engine.py",
			"src/opendv/agents/packs/ontology-first-mate/SKILL.md",
		],
		traceRows: [
			{
				signal: "crm_accounts.lei_code",
				before: "Attribute next to internal cust_id",
				after: "Flagged via CON-HUB-002 hint -> Steward confirms key role",
			},
			{
				signal: "Risk Policy PDF §4.2",
				before: "Unstructured compliance prose",
				after: "Anchored quote citation (doc_id, page=4, char spans)",
			},
		],
	},
	{
		id: "synthesis",
		tabLabel: "3. Blueprint & Defaults",
		heading: "Stage 3A · Zero-SQL Blueprint (L0) & Compiler Defaults (L1)",
		modeLabel: "JSON Blueprint -> Deterministic Compiler",
		modeTone: "empirical",
		rules: [
			"Zero-SQL Blueprint (OBJ-01)",
			"3-Pass L1 Fixpoint",
			"Auto Crosswalk ESAT (CON-LNK-004)",
			"Wide Numeric Guide (CON-TYP-001)",
		],
		whatHappens:
			"L0 proposes entity registries (Hubs), connections (Links), and history tables (Satellites) in pure JSON—never raw SQL—defaulting unlocked numerics wide (INT64 / DECIMAL(18+)). Then L1 separates PII tables, normalizes keys, and attaches Zone-3 crosswalk history esat_sal_* (CON-LNK-004).",
		whyHere:
			"Agents pick business structure while compilers enforce zero-regret invariants like esat_sal_* audit history. Keeping numeric widening opt-in inside L1/Bucket-A protects fixed-precision schemas like AI provenance DECIMAL(5,4).",
		whyNotElsewhere:
			"Too early in Stage 2: identity crosswalk tables do not exist yet. Never overwrite sealed Wave 2+ types or composite keys.",
		sourceModules: [
			"src/opendv/modeling/engine.py",
			"src/opendv/verifier/l1_codemods.py",
			"src/opendv/verifier/_l1_rules_alg.py",
			"src/opendv/verifier/_l1_alg_a1.py",
		],
		traceRows: [
			{
				signal: "sal_customer (CRM <-> ERP)",
				before: "Bare identity crosswalk without timeline",
				after: "L1 attaches Zone-3 esat_sal_customer (zero CON-LNK-004 risk)",
			},
			{
				signal: "credit_limit (INT32)",
				before: "Explicit 32-bit ERP integer",
				after:
					"L0 defaults INT64; opt-in L1 or Bucket-A widens without breaking locked contracts",
			},
			{
				signal: "crm_accounts.email",
				before: "Mixed with core customer attributes",
				after: "Isolated into sat_customer_crm_pii outside Z4 marts",
			},
		],
	},
	{
		id: "cegar",
		tabLabel: "4. Sandbox Proofs",
		heading: "Stage 3B · Symbolic Firewall & In-Memory DuckDB Proofs",
		modeLabel: "Symbolic + Empirical Prover",
		modeTone: "symbolic",
		rules: [
			"Structural Gates V1–V5 & V1b",
			"In-Memory DuckDB Probes (V6)",
			"Anti-Patterns V6b (DV-AP-*)",
			"Counterexample Loop (CEGAR)",
		],
		whatHappens:
			"Checks graph/ontology rules (V1–V5, V1b) and anti-pattern blockers (V6b), then executes temporary SQL inside :memory: DuckDB over masked rows to catch primary-key duplicates, orphan joins, same-batch collisions, and non-idempotent reloads.",
		whyHere:
			"Active defects (duplicate system-siloed entities DV-AP-001, orphan foreign keys, PII leaks DV-AP-009, key collisions) break Day-1 queries and must fail loudly until repaired.",
		whyNotElsewhere:
			"Treating these as advisory warnings would ship corrupted pipelines; running DuckDB before L1 would reject drafts before mechanical cleanup.",
		sourceModules: [
			"src/opendv/verifier/v1_structure.py",
			"src/opendv/verifier/v6b_antipatterns.py",
			"src/opendv/storage/_eval_runtime.py",
		],
		traceRows: [
			{
				signal: "hub_crm_cust + hub_erp_cust",
				before: "Two unbridged system-specific Hubs",
				after: "Blocked by DV-AP-001 until merged or bridged via sal_customer",
			},
			{
				signal: "sat_fund_nav (same-day batch)",
				before: "Two rows collide on (key, load_dts)",
				after:
					"DuckDB probe catches collision -> enables bitemporal applied_dts",
			},
		],
	},
	{
		id: "advisory",
		tabLabel: "5. Lock-In & Score",
		heading: "Stage 3C · Adversarial Review, Lock-In Constraints & Model Score",
		modeLabel: "Adversarial LLM + Advisory Scoring",
		modeTone: "advisory",
		rules: [
			"Waiver & Semantic Critic (V7)",
			"13 CON-* Rules / EVO-01..08",
			"6-Pillar Health Score (0–100)",
			"Horizon V8 + Brief",
		],
		whatHappens:
			"Audits semantic coherence and waivers (V7), scores overall schema health across 6 deduplicated pillars (with What-If patch simulation), ranks future migration cost across 13 CON-* lock-in checks, and promotes PDF-backed Horizon V8 risks.",
		whyHere:
			"Once valid, the remaining decisions hinge on future business plans—such as optional links using the -2 sentinel (CON-LNK-003) or whether 1:1 ESG scores (CON-SAT-001) will turn multi-vendor later.",
		whyNotElsewhere:
			"Forcing multi-active keys on every 1:1 table upfront creates needless query bloat; hiding these trade-offs until after release causes surprise Wave-2 rebuilds.",
		sourceModules: [
			"src/opendv/constraints/engine.py",
			"src/opendv/scoring/engine.py",
			"src/opendv/modeling/critics.py",
			"src/opendv/constraints/horizon_v8.py",
		],
		traceRows: [
			{
				signal: "partner_id NULL (-2 sentinel)",
				before: "Valid optional link with 42% NULL",
				after: "CON-LNK-003 advises downstream BI filters without blocking",
			},
			{
				signal: "sat_company_esg (1:1 today)",
				before: "Valid single-row history table",
				after: "CON-SAT-001 warns of key collision if 2nd ESG provider added",
			},
			{
				signal: "sal_customer & credit_limit",
				before: "Previously risked CON-LNK-004 / CON-TYP-001",
				after:
					"sal_customer auto-covered in L1; narrow numerics widened via PatchSimulator",
			},
		],
	},
	{
		id: "emit",
		tabLabel: "6. SQL Emit & Seal",
		heading: "Stage 4 · Pure SQL AST Compilation & Wave Seal",
		modeLabel: "Deterministic Compiler",
		modeTone: "empirical",
		rules: [
			"11 Warehouse Targets",
			"Deterministic SHA256 Hashing",
			"SQL Firewall (EVAL-AST-01)",
			"Wave Seal Lock Contract",
		],
		whatHappens:
			"Lowers the verified JSON blueprint cleanly into SQL or dbt models across 11 engines (Snowflake, Databricks, DuckDB, BigQuery, Postgres, dbt, Iceberg, Parquet, etc.), checks every query via EVAL-AST-01, and freezes Wave-1 contracts for additive Wave-2 growth.",
		whyHere:
			"Each database engine quotes identifiers, formats SHA256 inputs, and replaces views differently. Compiling only at the end guarantees multi-warehouse parity and zero SQL hallucinations.",
		whyNotElsewhere:
			"Generating SQL inside Stage 2 or Stage 3 locks designs to one vendor dialect and lets subtle string-concatenation bugs corrupt hash keys.",
		sourceModules: [
			"src/opendv/storage/dialects.py",
			"src/opendv/storage/sql_ast_verifier.py",
			"src/opendv/verifier/_v5_evolution.py",
		],
		traceRows: [
			{
				signal: "Compiled Warehouse SQL",
				before: "Target-neutral CertifiedVaultIR",
				after: "Verified Z0–Z4 SQL/dbt across 11 engines passing EVAL-AST-01",
			},
			{
				signal: "Wave 1 Schema Contract",
				before: "Editable Wave-1 blueprint",
				after:
					"EvolutionLockSpec freezes keys -> Wave 2 extensions go to *_ext_v2",
			},
		],
	},
];

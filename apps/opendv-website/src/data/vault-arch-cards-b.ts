import type { EngineComponentCard } from "./diagram-schema";

export const VAULT_COMPONENTS_B: readonly EngineComponentCard[] = [
	{
		id: "comp-linter",
		index: 4,
		plainName: "4. Symbolic Linter (V1–V6b)",
		modulePath: "src/opendv/verifier/ (v1_structure, v2_5_gates, v6b)",
		layerBadge: "STATIC LINTER",
		summary:
			"Think of ESLint for Data Vault: fast static rules inspect the JSON blueprint in milliseconds without booting a database.",
		responsibilities: [
			"Blocks bad warehouse designs: direct Hub-to-Hub joins (must use a Link), colliding ID keys, or UNRESOLVED columns.",
			"Enforces forward ontology alignment (Gate V1b DV-STR-018..023) and evaluates 13 CON-* Lock-In Constraints against EVO-01..08.",
			"Locks prior waves so Wave 2 can never break Wave 1 tables or drop existing columns, and isolates PII inside sat_*_pii.",
		],
		guardrail:
			"Guardrail: Never runs SQL on live data; core structural errors cannot be skipped or waived.",
		exBadge: "CATCHES BUGS",
		exInLabel: "INPUT: Cleaned JSON Plan from Auto-Fixer",
		exInText:
			"Bug 1: legacy_flag = UNRESOLVED\nBug 2: contact_email placed in sat_holding_position",
		exAction: "↓ Runs V1–V5 & V6b rules in memory",
		exOutLabel: "OUTPUT: Exact BLOCKER Diagnostics",
		exOutText:
			"[BLOCKER] V1 DV-COL-001: 'legacy_flag' is UNRESOLVED\n  -> Fix: set MODELED or OMITTED (>= 15-char reason)\n[BLOCKER] V6b DV-AP-009: PII in core Sat\n  -> Fix: split email into sat_contact_pii",
		outBadge: "GREEN OR RETRY",
		roleAndGuardrail:
			"Runs deterministic structural, naming, PII split (DV-AP-009), and Wave lock checks with structured error diffs.",
		exampleInput: "contact_email placed inside sat_holding_position",
		exampleAction: "Flags V6b DV-AP-009 violation -> feeds CEGAR repair",
		exampleOutput: "Clean bipartite Vault graph with zero unwaived errors",
		passPath:
			"When 0 violations remain, approves the blueprint for live testing in Component 5 (Sandbox Test Runner).",
		problemPath:
			"If any rule fails, triggers Auto-Retry. If budget runs out, blocks SQL export and displays diagnostics in Run Log.",
		techNote:
			"Under the hood: V1/V1b (DV-COL-001, DV-STR-018..023), V2–V5 (Alg A.9b, EVO-01..08 locks), V6b (17 anti-patterns), 13 CON-* Lock-In rules (Layer 2).",
		formalSpec: {
			summary:
				"Forward V1b ontology alignment, 17 anti-pattern checks (DV-AP-001..017), 13 CON-* Lock-In rules, & evolutionary locks.",
			ruleCodes: ["V1/V1b–V5", "V6b", "CON-*", "DV-AP-009"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "comp-sandbox",
		index: 5,
		plainName: "5. DuckDB Sample Prover",
		modulePath:
			"src/opendv/storage/prover/duckdb_prover.py + modeling/critics.py",
		layerBadge: "DRY-RUN TEST",
		summary:
			"Think of running integration tests in an in-memory DuckDB sandbox twice to prove the generated SQL runs cleanly.",
		responsibilities: [
			"Compiles temporary SQL, loads 3–4 masked sample rows in an isolated :memory: DuckDB, and verifies zero syntax errors.",
			"Runs the exact same load a SECOND time to prove idempotency (re-running inserts 0 duplicate rows).",
			"Computes the 6-pillar Model Quality Score with Bucket-A PatchSimulator and runs M-MAD V7/V8 Horizon critics.",
		],
		guardrail:
			"Guardrail: Runs strictly inside an ephemeral :memory: DuckDB sandbox—never touches production databases or unmasked PII.",
		exBadge: "2X LOAD PROOF",
		exInLabel: "INPUT: Linter-clean Plan + 3 AAPL sample rows",
		exInText:
			"Row 1: HLD_BRK_001 | cik=0001067983 | cusip=037833100\nAction: Build Z0->Z4 & load identical batch twice",
		exAction: "↓ Executes SQL twice in :memory: DuckDB",
		exOutLabel: "OUTPUT: Verified Idempotency & Lineage",
		exOutText:
			"Run 1 rows: hub_issuer=1, lnk_holding=1, mart=1\nRun 2 rows: hub_issuer=1, lnk_holding=1, mart=1\nDelta = 0 duplicates | PII in Mart = 0 -> PASS!",
		outBadge: "PROVEN SAFE",
		roleAndGuardrail:
			"Compiles Z0->Z4 in ephemeral :memory: DuckDB and executes a 2x load proof against masked sample rows.",
		exampleInput: "Linter-verified Vault IR + 3 masked sample rows",
		exampleAction:
			"Executes Run 1 -> Run 2 re-load & DV-DYN-001..015 assertions",
		exampleOutput: "CertifiedVaultIR (delta = 0, Zero Keys = 2)",
		passPath:
			"Stamps the blueprint as CERTIFIED, unlocking Component 6 (SQL & dbt Generator) to build final warehouse code.",
		problemPath:
			"If Run 2 creates duplicate rows or a SQL runtime error occurs, blocks certification and sends the DuckDB error to Retry.",
		techNote:
			"Under the hood: V6 :memory: DuckDB prover (DV-DYN-001..015), 6-Pillar Model Score + PatchSimulator, SQLGlot AST guard, M-MAD V7/V8 critics.",
		formalSpec: {
			summary:
				"Dynamic DuckDB proof, 6-pillar quality scoring, and M-MAD critics close the gap between static validity and runtime semantics.",
			ruleCodes: [
				"V6",
				"DV-DYN-001..015",
				"6-Pillar Score",
				"CertifiedVaultIR",
			],
			whitepaperAnchor: "#5-10k-table-scale-memory-sample-row-proof-11-targets",
		},
	},
	{
		id: "comp-compiler",
		index: 6,
		plainName: "6. SQL & dbt Compiler",
		modulePath: "src/opendv/storage/sql_compiler/",
		layerBadge: "CODE EMITTER",
		summary:
			"Think of a compiler backend: it reads only certified blueprints and emits clean SQL/dbt code for 11 platforms.",
		responsibilities: [
			"Generates Staging views (staging.stg_*), Raw Vault tables (hub_*, lnk_*, sat_*, sat_*_pii), Z3 PIT/Bridges, and Z4 views.",
			"Translates hash formulas accurately for DuckDB, Snowflake, BigQuery, Databricks, Postgres, Redshift, or dbt automate_dv.",
			"Seals the wave behind a cryptographic lock (LOCK-W001) and packages everything into .opendv.zip.",
		],
		guardrail:
			"Guardrail: Reads ONLY certified blueprints—even if someone clicks Export early, unverified drafts are rejected.",
		exBadge: "MULTI-TARGET",
		exInLabel: "INPUT: Certified Blueprint + Target = 'DuckDB + dbt'",
		exInText: "hub_issuer (cusip, TIER_1 GLOBAL)\nPrevious locks: LOCK-W001",
		exAction: "↓ Emits exact dialect SQL & seals Wave lock",
		exOutLabel: "OUTPUT: Ready-to-Run SQL / dbt Bundle",
		exOutText:
			"-- DuckDB: UNHEX(SHA256('6:GLOBAL||' || OCTET_LENGTH...))\n-- dbt:    {{ automate_dv.hub(yaml_metadata=...) }}\n-- Export: opendv_bundle.zip (0 ALTER TABLE locks)",
		outBadge: "READY TO SHIP",
		roleAndGuardrail:
			"Emits SQL only from CertifiedVaultIR—blocked on stale revisions, uncertified plans, or failed V6 checks.",
		exampleInput: "CertifiedVaultIR + target dialect selection",
		exampleAction:
			"Lowers dialect-specific hashing and Z0–Z4 views via SQLGlot",
		exampleOutput: "11-target SQL/dbt DDL & DML + .opendv.zip archive",
		passPath:
			"Delivers production SQL scripts, dbt models, and an exportable .opendv.zip archive ready for CI/CD.",
		problemPath:
			"Refuses to emit code if the blueprint is stale or uncertified (UNCERTIFIED_DRAFT / WAVE_SEALED guards).",
		techNote:
			"Under the hood: SQLGlot lowering, dialect_hashing.py (Alg A.5), wave_migrator.py (+W00N diffs), CertifiedVaultIR.",
		formalSpec: {
			summary:
				"Compile gate accepts only cryptographically bound CertifiedVaultIR revisions.",
			ruleCodes: ["Step 7 v7", "Alg A.5", "dialect_hashing"],
			whitepaperAnchor: "#5-10k-table-scale-memory-sample-row-proof-11-targets",
		},
	},
];

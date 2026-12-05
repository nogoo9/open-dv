import type { EngineComponentCard } from "./diagram-schema";

export const DAY2_COMPONENTS_B: readonly EngineComponentCard[] = [
	{
		id: "d2-guard",
		index: 4,
		plainName: "4. Lock Guard",
		modulePath: "src/opendv/verifier/_v5_evolution.py",
		layerBadge: "V5 LOCK FIREWALL",
		summary:
			"Think of a strict CI breaking-change detector: it rejects any wave edit that violates Wave 1 locks.",
		responsibilities: [
			"Runs DV-EVO-001..008: blocks deleted Hubs/Links/Sats, changed business keys, in-place Satellite additions, and dropped cols.",
			"Validates companion EXT epochs (epoch > prior) and ensures new columns receive field_id > HWM.",
			"Permits is_lossless_type_widening (INT -> BIGINT) while blocking precision narrowing (DV-EVO-007) and NOT NULL tightening (DV-EVO-008).",
		],
		guardrail:
			"Guardrail: Zero AI overrides and non-waivable blockers—any edit to a locked table is rejected 100% of the time.",
		exBadge: "BREAKAGE BLOCKED",
		exInLabel: "INPUT: Candidate Wave 2 Draft vs. LOCK-W001",
		exInText:
			"Test A: Added sub_advisor_code inside sat_holding_position\nTest B: Moved sub_advisor_code into sat_holding_ext_w2",
		exAction: "↓ Diffs Wave 2 IR against LOCK-W001 rules",
		exOutLabel: "OUTPUT: DV-EVO-006 Catch vs. Clean Pass",
		exOutText:
			"Test A -> [BLOCKER] DV-EVO-006: Added col in-place on locked Sat\nTest B -> PASS (EXT epoch=2, field_id=15 > HWM 14)",
		outBadge: "PARITY PROVEN",
		roleAndGuardrail:
			"Rejects dropped columns, renamed Hub keys, or narrowed types on sealed waves.",
		exampleInput: "Attempted DROP COLUMN shares on sealed Wave 1 table",
		exampleAction:
			"Matches locked EvolutionLockSpec field IDs against candidate Wave N+1.",
		exampleOutput: "Emits actionable breaking-change diagnostic.",
		passPath:
			"Approves the Wave 2 blueprint for Component 5 (Migration Builder) to generate incremental DDL.",
		problemPath:
			"Any DV-EVO-001..008 violation halts compilation and sends the breaking diff back to Planner.",
		techNote:
			"Under the hood: verify_v5_evolution, DV-EVO-001..008, is_lossless_type_widening (Layer 2).",
		formalSpec: {
			summary:
				"Enforces V5 DV-EVO-001..008 evolution guarantees and byte limits.",
			ruleCodes: ["V5", "DV-EVO-001..008"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "d2-migrator",
		index: 5,
		plainName: "5. Migration Builder",
		modulePath: "src/opendv/storage/sql_compiler/wave_migrator.py",
		layerBadge: "INCREMENTAL DDL",
		summary:
			"Think of schema migration diffs baked into the compiler: it compares Wave 1 vs Wave 2 and emits pure V002 scripts.",
		responsibilities: [
			"Compares prior_certified_ir against CertifiedVaultIR to emit only new CREATE TABLE statements and safe Z0/Z1/Z3 additions.",
			"Emits dialect-verified EVO-04 widening via SQLGlot AST without ever emitting unparsed command fallbacks.",
			"Guarantees zero DROP statements and zero ALTER touches on Z2 Raw Vault historical tables.",
		],
		guardrail:
			"Guardrail: Only runs on Gate V5-verified specs; never generates destructive DROP COLUMN or TRUNCATE steps.",
		exBadge: "ADDITIVE SQL DIFF",
		exInLabel: "INPUT: Certified Wave 1 + Certified Wave 2 + Dialect",
		exInText:
			"New: sat_stewardship_contact_pii, sat_holding_ext_w2\nWidened: sat_holding_position.shares (INT -> BIGINT)",
		exAction: "↓ Diffs IR schemas via SQLGlot AST builder",
		exOutLabel: "OUTPUT: V002__wave_2_migration.sql (DuckDB / Snowflake)",
		exOutText:
			"CREATE TABLE IF NOT EXISTS raw_vault.sat_holding_ext_w2 (...);\nCREATE TABLE IF NOT EXISTS raw_vault.sat_stewardship_contact_pii (...);\nALTER TABLE raw_vault.sat_holding_position ALTER COLUMN shares TYPE BIGINT;",
		outBadge: "V002 READY",
		roleAndGuardrail:
			"Emits additive CREATE / ADDITION SQL scripts anchored to the sealed wave.",
		exampleInput: "Certified Wave 2/3 additive IR delta",
		exampleAction: "Generates non-destructive SQL and dbt model updates.",
		exampleOutput: "Runnable additive migration scripts for all 11 targets.",
		passPath:
			"Passes both V001 and the newly minted V002 migration script into Component 6 (Upgrade Prover).",
		problemPath:
			"Fails fast before emitting SQL if SQLGlot AST checks detect unparsed command nodes or uncertified wave state.",
		techNote:
			"Under the hood: WaveMigrator, compile_wave_migration, _alter_widen_column_sql, 0 Z2 drops (Layer 2).",
		formalSpec: {
			summary:
				"Compiles +W00N additive DDL anchored to active_vault_ir_rev_id.",
			ruleCodes: ["WaveMigrator", "EVO-08"],
			whitepaperAnchor: "#4-day-2-wave-evolution-evo-01-08-guarantees",
		},
	},
	{
		id: "d2-prover",
		index: 6,
		plainName: "6. Upgrade Prover",
		modulePath: "src/opendv/storage/prover/duckdb_prover.py",
		layerBadge: "UPGRADE CI TEST",
		summary:
			"Think of testing v1 -> v2 database upgrades in CI before prod: it seeds Wave 1 rows, runs V002, and proves zero regressions.",
		responsibilities: [
			"Executes Wave 1 DDL (V001), inserts Wave 1 sample rows (HLD_BRK_001), then applies V002 / V003 live in :memory: DuckDB.",
			"Verifies vw_holdings_current returns untouched Wave 1 numbers alongside newly attached Wave 2/3 rows.",
			"Seals the next LOCK-W002 / LOCK-W003 manifest ready for .opendv.zip export.",
		],
		guardrail:
			"Guardrail: Every upgrade proof runs inside an isolated :memory: DuckDB sandbox—zero risk to live production warehouses.",
		exBadge: "V001 -> V002 TEST",
		exInLabel: "INPUT: V001 Seed Rows + V002__wave_2.sql + Wave 2 Sample",
		exInText:
			"Pre-existing row: HLD_BRK_001 (300,000,000 shares)\nUpgrade batch: ESG proxy + custody PDF + EU LEI / restated NAV",
		exAction: "↓ Applies migration live on top of seeded W1 DB",
		exOutLabel: "OUTPUT: Verified Zero-Regression Upgrade & LOCK-W002",
		exOutText:
			"W1 query vw_holdings_current -> 300,000,000 (UNCHANGED!)\nW3 query sat_fund_nav -> 216.28 & 245.00 (BOTH KEPT!)\nNext Lock Sealed: LOCK-W002 + LOCK-W003 READY",
		outBadge: "UPGRADE CERTIFIED",
		roleAndGuardrail:
			"Applies Wave N -> N+1 migrations in :memory: DuckDB and proves historical continuity.",
		exampleInput: "Seeded Wave 1 + additive Wave 2/3 SQL",
		exampleAction:
			"Verifies Wave 1 rows survive untouched and Wave 3 restatements query cleanly.",
		exampleOutput:
			"Certified multi-wave receipt + portable .opendv.zip export.",
		passPath:
			"Delivers tested additive SQL migrations, dbt models, and updated lockfiles ready for deployment.",
		problemPath:
			"If applying V002 breaks Wave 1 views or fails 2x idempotency, blocks Wave 2 release and loops DuckDB error back.",
		techNote:
			"Under the hood: :memory: DuckDB multi-wave replay, DV-DYN-001..015, LOCK-W00N chain (Layer 2).",
		formalSpec: {
			summary:
				"Validates multi-wave continuity inside :memory: DuckDB sandbox.",
			ruleCodes: ["V6", ".opendv.zip"],
			whitepaperAnchor: "#5-10k-table-scale-memory-sample-row-proof-11-targets",
		},
	},
];

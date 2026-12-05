import type { EngineComponentCard } from "./diagram-schema";

export const VAULT_COMPONENTS_A: readonly EngineComponentCard[] = [
	{
		id: "comp-job-runner",
		index: 1,
		plainName: "1. Job Runner",
		modulePath: "src/opendv/service/ + src/opendv/models/",
		layerBadge: "ORCHESTRATION",
		summary:
			"Think of an API controller + typed contracts: it validates inputs, tracks file changes, and streams live build status.",
		responsibilities: [
			"Checks whether CSVs, Parquet files, or Graph A changed since the last build ('is stale?').",
			"Keeps strict data schemas across every step so malformed JSON never crashes the compiler.",
			"Turns verification errors into plain decision cards and status banners for UI and CLI.",
		],
		guardrail:
			"Guardrail: Never runs database queries or writes SQL—it only coordinates jobs and validates contracts.",
		exBadge: "RUN STARTUP",
		exInLabel: "INPUT: User clicks 'Build Vault' in Stage 3",
		exInText:
			"Graph A (v1) + sec_13f_holdings.csv (v2 updated)\nRule: Check staleness & validate project state",
		exAction: "↓ Validates state & opens run",
		exOutLabel: "OUTPUT: Clean Job Context -> Passed to AI Drafter",
		exOutText:
			"status: RUNNING (stale flag cleared)\nbudget: 12 turns max | lock: LOCK-W001 loaded\nsse_stream: 'Starting Vault synthesis...'",
		outBadge: "PASS / BLOCK",
		roleAndGuardrail:
			"Checks wave staleness, validates project locks, and turns verifier failures into human-readable decision cards.",
		exampleInput: "Committed Graph A revision + active Wave lock",
		exampleAction:
			"Initializes run budget, staleness check, and SSE status stream",
		exampleOutput: "Validated synthesis job passed to AI Blueprint Drafter",
		passPath:
			"Hands a verified, tamper-free input package to Component 2 (AI Drafter) and streams live progress to the browser.",
		problemPath:
			"If an upstream file or ontology changed, it pauses or shows an 'Open wave is stale' alert before emitting stale SQL.",
		techNote:
			"Under the hood: OpenDVService, StrictModel, sha256_jcs, guided_translator.py (Layers 4 & 1).",
		formalSpec: {
			summary:
				"Manages CEGAR execution budget, lock hashes, and deterministic hold states.",
			ruleCodes: ["OpenDVService", "StrictModel", "S3 Run"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "comp-drafter",
		index: 2,
		plainName: "2. AI Blueprint Drafter",
		modulePath: "src/opendv/modeling/ + src/opendv/agents/",
		layerBadge: "AI DESIGNER",
		summary:
			"Think of an architect sketching a JSON blueprint: the AI proposes Hubs, Links, and Satellites, writing zero raw SQL.",
		responsibilities: [
			"Reads Graph A concepts, sample column stats, and PDF rules to propose which Vault tables to create.",
			"For large warehouses (>40 tables), shards work across parallel worker agents sharing the same Hub keys.",
			"Flags new concepts not yet in Graph A and pauses to ask a human if two business keys collide.",
		],
		guardrail:
			"Guardrail: Strictly forbidden from writing SQL strings or touching DuckDB—it can only emit structured JSON.",
		exBadge: "DRAFT JSON",
		exInLabel: "INPUT: Graph A + sec_13f_holdings.csv columns",
		exInText:
			"Concepts: InstitutionalFiler (cik), Issuer (cusip)\nExtra col: esg_engagement_id (not in Graph A v1)",
		exAction: "↓ AI drafts structured JSON blueprint",
		exOutLabel: "OUTPUT: Draft JSON Plan (No SQL)",
		exOutText:
			"hubs: [hub_filer(cik), hub_issuer(cusip)]\nlinks: [lnk_holding]\nsats: [sat_holding_position, sat_contact_pii]\nproposals: [add esg_engagement_id to Graph A?]",
		outBadge: "TO CHECKER",
		roleAndGuardrail:
			"Proposes Hubs, Links, Satellites, PITs, and column triage dispositions as structured JSON—zero raw SQL.",
		exampleInput: "Graph A concepts + Graph B source profiles",
		exampleAction:
			"Generates DraftVaultIR (or sharded DraftShardIR for 10k scale)",
		exampleOutput: "JSON table blueprint + column triage ledger",
		passPath:
			"Sends the draft JSON blueprint forward to Component 3 (Auto-Fixer) and Component 4 (Rule Checker).",
		problemPath:
			"If two columns tie on meaning, it pauses for human input. When a verifier rejects its draft, the retry loop feeds the error back here.",
		techNote:
			"Under the hood: 3-Loop CEGAR, _sharding.py, DraftVaultIR / DraftShardIR, ontology_proposals (Layer 3).",
		formalSpec: {
			summary:
				"LLMs emit typed DraftVaultIR proposals only; SQL syntax never crosses the model boundary.",
			ruleCodes: ["DraftVaultIR", "DraftShardIR", "CEGAR Loop 1"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
	{
		id: "comp-autofixer",
		index: 3,
		plainName: "3. Deterministic Auto-Fixer",
		modulePath: "src/opendv/verifier/l1_codemods.py + _l1_*.py",
		layerBadge: "DETERMINISTIC PYTHON",
		summary:
			"Think of Prettier + an automatic codemod: pure Python cleans up the AI's JSON before the strict linter runs.",
		responsibilities: [
			"Merges parallel AI worker shards into one unified blueprint and removes duplicate columns.",
			"Attaches exact byte-length hashing recipes and Data Vault Zero Keys (-1 Unknown, -2 Error).",
			"Scans every physical source column: if the AI forgot to mention a column, it stamps it UNRESOLVED.",
		],
		guardrail:
			"Guardrail: Zero AI prompts and zero SQL execution—100% deterministic Python transforms.",
		exBadge: "COLUMN DIFF",
		exInLabel: "INPUT: 6 CSV cols vs AI draft covering 5 cols",
		exInText:
			"CSV cols: [holding_id, cik, cusip, shares, value, legacy_flag]\nAI mentioned: 5 cols (forgot 'legacy_flag')",
		exAction: "↓ Auto-diffs draft vs raw CSV headers",
		exOutLabel: "OUTPUT: Normalized Plan + UNRESOLVED Stamp",
		exOutText:
			"cusip       -> MODELED (hub_issuer, GLOBAL BKCC)\nshares      -> MODELED (sat_holding_position)\nlegacy_flag -> UNRESOLVED  <-- caught automatically!",
		outBadge: "PRE-CHECKED",
		roleAndGuardrail:
			"Normalizes key recipes, attaches Zero Keys, merges sharded proposals, and injects UNRESOLVED on omitted columns.",
		exampleInput: "Raw DraftVaultIR candidate JSON",
		exampleAction: "Applies pure-Python Alg A.5 key framing & column diffing",
		exampleOutput: "Normalized IR ready for symbolic rule verification",
		passPath:
			"Promotes the cleaned blueprint so Component 4 (Rule Checker) can audit every single rule deterministically.",
		problemPath:
			"Stamping missed columns as UNRESOLVED guarantees the next step catches any silent column drops.",
		techNote:
			"Under the hood: merge_draft_shards, inject_unresolved_triage, Alg A.5 recipes, CertifiedVaultIR candidate (Layer 2).",
		formalSpec: {
			summary:
				"L1 pure-Python codemods stamp UNRESOLVED columns and Alg A.5 key recipes.",
			ruleCodes: ["L1", "merge_draft_shards", "inject_unresolved_triage"],
			whitepaperAnchor: "#3-3-loop-cegar-synthesis-verification-stack",
		},
	},
];

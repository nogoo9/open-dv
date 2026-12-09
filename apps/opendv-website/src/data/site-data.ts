import {
	type VersionLookupOptions,
	resolveOpenDvVersion,
} from "../lib/version";
import type {
	QuickStartModeTab,
	StorageTargetSpec,
	WhatsNewCard,
} from "./diagram-schema";
import dialectSamples from "./fixtures/dialect-sql-samples.json";
import type {
	DialectTabSample,
	DocRef,
	FailureModeCard,
	LifecyclePillar,
	LocalGuaranteeCard,
	NavLinkSpec,
	SiteMeta,
	VaultPrimitiveCard,
} from "./types";

export type * from "./types";

export const SITE_ROUTES = {
	overview: "/",
	tutorials: "/tutorials/",
	blog: "/blog/",
	whitepaper: "/blog/technical-whitepaper/",
	rss: "/blog/rss.xml",
	about: "/about/",
} as const;

export const getSiteVersion = (opts?: VersionLookupOptions): string =>
	resolveOpenDvVersion(opts);

export const SITE_META: SiteMeta = {
	name: "open-dv",
	version: resolveOpenDvVersion(),
	license: "Apache-2.0",
	repoUrl: "https://github.com/nogoo9/open-dv",
	docsBaseUrl: "https://github.com/nogoo9/open-dv/blob/main/docs",
	heroInstallCmd: "uv sync && uv run opendv serve",
	tourDurationSec: 240,
};

export const DOC_REFS: readonly DocRef[] = [
	{
		id: "v2-arch",
		label: "V2 Clean-Sheet Architecture",
		path: "designs/v2-clean-sheet-architecture.md",
		topic:
			"Clean-sheet V2 architecture: 5-table project.sqlite, VaultSchemaIR v2.0, 11 targets & 36 ErrorCodes",
	},
	{
		id: "v2-ui",
		label: "V2 Workbench UI Design",
		path: "designs/v2-workbench-ui-design.md",
		topic:
			"4-Stage Guided ⇄ Observatory Workbench, Budget Meter, DV Schema Explorer, Run Explorer & WCAG AA tokens",
	},
	{
		id: "docs/29",
		label: "Discovery, Grounding & Evolution Scenarios",
		path: "29-discovery-grounding-and-evolution-scenarios.md",
		topic:
			"SCEN-01..09 Discovery, FIBO PATH_A1/A2 vs PATH_B1/B2 grounding, BKCC & multi-wave evolution matrix",
	},
	{
		id: "docs/30",
		label: "Enterprise DV 2.0 Modeling & CEGAR Loops",
		path: "30-enterprise-dv2-modeling-and-loop-engineering.md",
		topic:
			"TRAP-01..12 benchmarks, 3-Loop CEGAR, V8 Horizon Critic (BRK-01..08) & .opendv.zip portability",
	},
	{
		id: "docs/31",
		label: "V2 E2E Requirements & UAT Matrix",
		path: "31-v2-e2e-requirements-gaps-and-uat-spec.md",
		topic:
			"Consolidated V2 E2E requirements and 89-item full-stack browser & CLI UAT matrix",
	},
	{
		id: "docs/32",
		label: "Steps 1–7 User Experience Guide",
		path: "32-v2-user-experience-and-scenario-guide.md",
		topic:
			"Steps 1–7 Guided UX guide, 20-scenario playbook (SCEN/MOD/OPS) & offline readiness flags",
	},
	{
		id: "docs/16",
		label: "Unified CLI & MCP Reference",
		path: "16-cli-reference.md",
		topic:
			"Unified Typer opendv CLI (in-process & --api-url) + 37-tool stdio MCP (schemas/v2/cli-spec.json)",
	},
];

export const PRIMARY_NAV_LINKS: readonly NavLinkSpec[] = [
	{ label: "Overview", target: SITE_ROUTES.overview, routeKey: "home" },
	{ label: "Tutorials", target: SITE_ROUTES.tutorials, routeKey: "tutorials" },
	{ label: "Blog", target: SITE_ROUTES.blog, routeKey: "blog" },
	{ label: "About", target: SITE_ROUTES.about, routeKey: "about" },
];

export const WHATS_NEW_CARDS: readonly WhatsNewCard[] = [
	{
		id: "whats-new-v2-1-0",
		badge: "v2.1.0 Release",
		title: "What's New in v2.1.0",
		summary:
			"Stage 1 async upload & OCR queue, Stage 2 100% column accountability, Stage 3 live progress & Decisions, and bundled agent skills.",
		href: "/blog/v2-1-0-release/",
		ctaLabel: "Read Release Notes →",
	},
	{
		id: "current-architecture",
		badge: "Architecture",
		title: "Current System Architecture",
		summary:
			"5-layer Python core, 4-stage Workbench-to-pipeline mapping, 97 CLI subcommands across 14 entries, and Data Vault 2.0 invariants.",
		href: "/blog/architecture/",
		ctaLabel: "Explore Architecture & Guide →",
	},
	{
		id: "agentic-dv2-series",
		badge: "3-Part Series",
		title: "Agentic DV 2.0 Modeling (3-Part Series)",
		summary:
			"Trace one 5-table dataset from profiling and human holds through deterministic codemods, DuckDB proofs, and Wave-2 evolution.",
		href: "/blog/agentic-modeling-context-and-synthesis/",
		ctaLabel: "Read Part 1 →",
	},
];

export const WHY_FAILURE_MODES: readonly FailureModeCard[] = [
	{
		id: "collision",
		title: "1. Silent Key Collisions Across Files",
		symptom:
			"Two CSV or SQL feeds share a column name like id or cik that represents different business entities.",
		impact:
			"Naive SQL joins unrelated records while domain rules buried inside PDFs go unapplied.",
	},
	{
		id: "overwrite",
		title: "2. Overwritten Audit History & Fragile Alters",
		symptom:
			"UPDATE-in-place overwrites prior snapshots and restated measurements.",
		impact:
			"Audit lineage vanishes and schema additions force risky ALTER TABLE lock windows.",
	},
	{
		id: "boilerplate",
		title: "3. Heavy Data Vault Engineering Tax",
		symptom:
			"Hand-writing byte-prefixed SHA-256 keys, Zero Keys, Ghost rows, PITs, and EXT tables.",
		impact:
			"Teams spend weeks coding repetitive staging and temporal boilerplate by hand.",
	},
	{
		id: "ai-drift",
		title: "4. Unguarded LLM SQL Drift",
		symptom:
			"Direct prompt-to-DDL tools drop source columns silently and mix PII into core tables.",
		impact:
			"Dialects diverge and Wave 2 additions break downstream views silently.",
	},
];

export const AGENTIC_PILLARS: readonly LifecyclePillar[] = [
	{
		id: "pillar-ontology",
		title: "1. Reconcile Concepts Before SQL",
		summary:
			"Profile tables and PDFs locally, pause at Clarification Holds on ambiguous IDs, and enforce 100% column accountability.",
		href: "#how-it-works",
	},
	{
		id: "pillar-proof",
		title: "2. AI Plans JSON; Firewall Proves SQL",
		summary:
			"Agents emit declarative Data Vault IR while symbolic checks and :memory: DuckDB prove every row and invariant.",
		href: "#strategy",
	},
	{
		id: "pillar-waves",
		title: "3. Seal Waves & Evolve Additively",
		summary:
			"Freeze certified Wave 1 keys and onboard new feeds and restatements additively without ALTER IN-PLACE rewrites.",
		href: "#resilience",
	},
];

export const VAULT_PRIMITIVES: readonly VaultPrimitiveCard[] = [
	{
		id: "hub",
		title: "Hub · Unique Business Keys",
		plainRole:
			"Stores distinct canonical keys (filer CIK, issuer CUSIP) plus BKCC scope—zero mutable attributes.",
		sqlPattern: "hub_filer(hub_filer_hk, filer_cik, bkcc, load_dts)",
	},
	{
		id: "link",
		title: "Link / Same-As · Relationships",
		plainRole:
			"Connects Hubs via hash keys (lnk_holding) or bridges new ID regimes (sal_issuer_lei) safely.",
		sqlPattern: "lnk_holding(lnk_holding_hk, hub_filer_hk, hub_issuer_hk)",
	},
	{
		id: "sat",
		title: "Satellite / EXT · Append-Only History",
		plainRole:
			"Records every share, NAV, or ESG snapshot by timestamp + change hash; EXT adds new epoch columns.",
		sqlPattern:
			"sat_holding_position(hub_holding_hk, load_dts, sat_hash_diff, shares)",
	},
	{
		id: "pii",
		title: "PII Satellite · Isolated Privacy Zone",
		plainRole:
			"Moves emails and contact attributes out of analytical Satellites into strict privacy-isolated tables.",
		sqlPattern: "sat_contact_pii(hub_filer_hk, load_dts, contact_email_masked)",
	},
];

export const STORAGE_TARGETS: readonly StorageTargetSpec[] = [
	{ id: "duckdb", label: "DuckDB", kind: "sql" },
	{ id: "snowflake", label: "Snowflake", kind: "sql" },
	{ id: "bigquery", label: "BigQuery", kind: "sql" },
	{ id: "databricks", label: "Databricks UC", kind: "sql" },
	{ id: "postgres", label: "Postgres", kind: "sql" },
	{ id: "tsql", label: "SQL Server / Fabric", kind: "sql" },
	{ id: "redshift", label: "Redshift", kind: "sql" },
	{ id: "clickhouse", label: "ClickHouse", kind: "sql" },
	{ id: "dbt", label: "dbt / automate_dv", kind: "format" },
	{ id: "iceberg", label: "Apache Iceberg", kind: "format" },
	{ id: "parquet", label: "Parquet", kind: "format" },
];

export const DIALECT_SQL_TABS: readonly DialectTabSample[] =
	dialectSamples.tabs;

export const QUICKSTART_MODES: readonly QuickStartModeTab[] = [
	{
		id: "workbench",
		label: "Web Workbench :8420",
		summary:
			"Inspect files, answer clarification holds, run :memory: DuckDB proofs, and export SQL in your browser.",
		commands: [
			"uv sync",
			"uv run opendv --json doctor",
			"uv run opendv secrets set",
			"uv run opendv serve --host 127.0.0.1 --port 8420",
		],
	},
	{
		id: "cli",
		label: "CLI Project & .opendv.zip",
		summary:
			"Script reproducible projects, switch domain modes, verify gates in CI, and export portable ZIP bundles.",
		commands: [
			"uv run opendv project init --project am_demo --domain-mode fibo",
			"uv run opendv --json vault verify --project am_demo",
			"uv run opendv project export --project am_demo --out am_demo.opendv.zip",
		],
	},
	{
		id: "mcp",
		label: "MCP & Stateless CI",
		summary:
			"Run local document parsing or expose scoped project state to agy, Claude, and Gemini agents via stdio MCP.",
		commands: [
			"uv run opendv mcp serve",
			"uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf",
			"uv run opendv --json model verify --project am_demo",
		],
	},
	{
		id: "skills",
		label: "Standalone Skills",
		summary:
			"Export the bundled data-vault-2-modeling and open-dv skills into external coding agents with zero project DB required.",
		commands: [
			"uv run opendv skills list",
			"uv run opendv skills export --skill data-vault-2-modeling --target agents",
		],
	},
];

export const LOCAL_GUARANTEES: readonly LocalGuaranteeCard[] = [
	{
		id: "keyring",
		title: "OS Keyring Secret Isolation",
		detail:
			"API keys stay in KeyringSecretStore (Windows Credential Locker / macOS Keychain / SecretService), never SQLite or client bundles.",
	},
	{
		id: "harnesses",
		title: "Model-Agnostic Harnesses + CegarPolicy",
		detail:
			"Switch freely across agy, claude-cli, claude, and gemini harnesses while deterministic verification enforces identical quality gates.",
	},
	{
		id: "loopback",
		title: "Fail-Closed Loopback Security",
		detail:
			"opendv serve binds strictly to 127.0.0.1:8420 by default and exits 40 on unauthenticated non-loopback binds.",
	},
];

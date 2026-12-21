import {
	resolveCliEntryCount,
	resolveCliSubcommandCount,
	resolveOpenDvVersion,
	type VersionLookupOptions,
} from "../lib/version";
import type { StorageTargetSpec, WhatsNewCard } from "./diagram-schema";
import dialectSamples from "./fixtures/dialect-sql-samples.json";

export { LOCAL_GUARANTEES, QUICKSTART_MODES } from "./site-quickstart-data";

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
	docs: "/guides/introduction/",
	tutorials: "/tutorials/",
	blog: "/blog/",
	whitepaper: "/blog/technical-whitepaper/",
	rss: "/blog/rss.xml",
	about: "/about/",
} as const;

export const getSiteVersion = (opts?: VersionLookupOptions): string =>
	resolveOpenDvVersion(opts);

const CLI_SUBCOMMAND_COUNT = resolveCliSubcommandCount();
const CLI_ENTRY_COUNT = resolveCliEntryCount();

export const SITE_META: SiteMeta = {
	name: "open-dv",
	version: resolveOpenDvVersion(),
	license: "Apache-2.0",
	repoUrl: "https://github.com/nogoo9/open-dv",
	docsBaseUrl: "https://github.com/nogoo9/open-dv/blob/main/docs",
	heroInstallCmd: "uv tool install open-dv-py && opendv serve",
	tourDurationSec: 240,
};

export const DOC_REFS: readonly DocRef[] = [
	{
		id: "v2-arch",
		label: "V2 Clean-Sheet Architecture",
		path: "designs/v2-clean-sheet-architecture.md",
		topic:
			"Clean-sheet V2 architecture: 7-table project.sqlite, VaultSchemaIR v2.0, 11 targets & 36 ErrorCodes",
	},
	{
		id: "v2-ui",
		label: "V2 Workbench UI Design",
		path: "designs/v2-workbench-ui-design.md",
		topic:
			"4-Stage Guided ⇄ Observatory Workbench (Setup, Concepts, Vault, Export), Budget Meter, Run Explorer, /guide & WCAG AA tokens",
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
		label: "4-Stage Workbench UX & Scenario Guide",
		path: "32-v2-user-experience-and-scenario-guide.md",
		topic:
			"4-Stage Guided UX guide, split SQLite (project.sqlite + .runtime/runtime.sqlite), 20-scenario playbook (SCEN/MOD/OPS) & offline readiness",
	},
	{
		id: "docs/16",
		label: "Unified CLI & MCP Reference",
		path: "16-cli-reference.md",
		topic: `Unified Typer opendv CLI (${CLI_SUBCOMMAND_COUNT} subcommands across ${CLI_ENTRY_COUNT} entries) & stdio MCP (schemas/v2/cli-spec.json)`,
	},
];

export const PRIMARY_NAV_LINKS: readonly NavLinkSpec[] = [
	{ label: "Overview", target: SITE_ROUTES.overview, routeKey: "home" },
	{ label: "Docs", target: SITE_ROUTES.docs, routeKey: "docs" },
	{ label: "Tutorials", target: SITE_ROUTES.tutorials, routeKey: "tutorials" },
	{ label: "Blog", target: SITE_ROUTES.blog, routeKey: "blog" },
	{ label: "About", target: SITE_ROUTES.about, routeKey: "about" },
];

export const WHATS_NEW_CARDS: readonly WhatsNewCard[] = [
	{
		id: "whats-new-v2-4-0",
		badge: "v2.4.0 · 100k Scaling & Federation",
		title: "What's New in v2.4.0",
		summary:
			"Merkle JCS storage & 1 GiB streaming archives, 5,000-table Stage 3A/3B delta waves, Git Conformance Packs with vw_port_* views, and <=150-node LOD UI.",
		href: "/blog/v2-4-0-release/",
		ctaLabel: "Read Changelog →",
	},
	{
		id: "current-architecture",
		badge: "Architects · 5-Layer Core",
		title: "Current System Architecture",
		summary: `5-layer Python core, 4-stage Workbench mapping, ${CLI_SUBCOMMAND_COUNT} CLI subcommands across ${CLI_ENTRY_COUNT} entries, and Data Vault 2.0 invariants.`,
		href: "/blog/architecture/",
		ctaLabel: "Explore Architecture & Guide →",
	},
	{
		id: "agentic-dv2-series",
		badge: "Engineers · 3-Part Walkthrough",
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
		title: "1. Agree on Meaning Before SQL",
		summary:
			"Profile tables & PDFs locally across 5 industry packs and 6 DomainPacks, pause on colliding keys, and enforce 100% column accountability.",
		href: "#how-it-works",
	},
	{
		id: "pillar-proof",
		title: "2. AI Plans Blueprints; Math Proves SQL",
		summary:
			"Agents draft declarative Data Vault Blueprints while symbolic gates, 6-Pillar Model Scoring, 13 Lock-In Rules, and :memory: DuckDB prove every invariant.",
		href: "#strategy",
	},
	{
		id: "pillar-waves",
		title: "3. Seal Waves & Evolve Additively",
		summary:
			"Freeze certified Wave 1 keys behind WAVE LOCK and onboard new feeds and restatements additively with zero ALTER rewrites.",
		href: "#resilience",
	},
];

export const VAULT_PRIMITIVES: readonly VaultPrimitiveCard[] = [
	{
		id: "hub",
		roleBadge: "Identity",
		title: "Hub · Unique Business Keys",
		plainRole:
			"Stores distinct canonical keys (filer CIK, issuer CUSIP) plus Business Key Collision Code (BKCC) scope—zero mutable attributes.",
		sqlPattern: "hub_filer(hub_filer_hk, filer_cik, bkcc, load_dts)",
	},
	{
		id: "link",
		roleBadge: "Relationships",
		title: "Link / Same-As · Relationships",
		plainRole:
			"Connects Hubs via hash keys (lnk_holding) or bridges new ID regimes (sal_issuer_lei) safely.",
		sqlPattern: "lnk_holding(lnk_holding_hk, hub_filer_hk, hub_issuer_hk)",
	},
	{
		id: "sat",
		roleBadge: "Append-Only History",
		title: "Satellite / EXT · Append-Only History",
		plainRole:
			"Records every share, NAV, or ESG snapshot by timestamp + change hash; EXT adds new epoch columns.",
		sqlPattern:
			"sat_holding_position(hub_holding_hk, load_dts, sat_hash_diff, shares)",
	},
	{
		id: "pii",
		roleBadge: "Isolated Privacy",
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

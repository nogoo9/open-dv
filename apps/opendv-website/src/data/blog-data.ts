export type BlogCategory =
	| "Whitepaper"
	| "Architecture"
	| "Resources"
	| "Releases";

export interface BlogSeriesMeta {
	readonly id: string;
	readonly title: string;
	readonly part: number;
	readonly total: number;
}

export type BlogSource =
	| { readonly kind: "local" }
	| {
			readonly kind: "repo-doc";
			readonly repoRelPath:
				| "docs/guide/technical-whitepaper.md"
				| "docs/DV2_AGENT_REFERENCE_GUIDE.md"
				| "docs/ARCHITECTURE.md";
	  };

export type BlogLifecycleMeta =
	| { readonly lifecycle: "evergreen" }
	| {
			readonly lifecycle: "point-in-time";
			readonly openDvVersion?: string | undefined;
			readonly commitHash?: string | undefined;
	  };

export type BlogPostEntry = BlogLifecycleMeta & {
	readonly slug: string;
	readonly title: string;
	readonly summary: string;
	readonly publishedAt: string;
	readonly author: string;
	readonly category: BlogCategory;
	readonly source: BlogSource;
	readonly featured?: boolean | undefined;
	readonly ogImage?: string | undefined;
	readonly series?: BlogSeriesMeta | undefined;
};

export const BLOG_SERIES_INTROS: Readonly<Record<string, string>> = {
	"ontology-deep-dive":
		"Read sequentially from structured table profiling (Part 1) through policy document parsing (Part 2) to unified Step-4 overlay grounding (Part 3).",
	"agentic-dv2-modeling":
		"Trace one 5-table online-retail dataset through Open-DV's managed Mode-2 modeling pipeline: profiling and declarative synthesis (Part 1), deterministic codemods and DuckDB proofs (Part 2), and critics, SQL output, and Wave-2 evolution (Part 3).",
};

export const BLOG_POSTS: readonly BlogPostEntry[] = [
	{
		slug: "technical-whitepaper",
		title: "Open-DV V2 Technical Whitepaper",
		summary:
			"Authoritative specification of Three-Graph Separation, 5-Layer Downward DAG, KeyTierEnum & BKCC, 3-Loop CEGAR V1–V8 Verification, Day-2 Evolution, and 11 Storage Targets.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Whitepaper",
		source: {
			kind: "repo-doc",
			repoRelPath: "docs/guide/technical-whitepaper.md",
		},
		lifecycle: "evergreen",
		featured: true,
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "ontology-structured-data",
		title: "Building Shared Ontologies from Structured Data",
		summary:
			"How Module 1A turns SQLite, DuckDB, Parquet, CSV, and XLSX sources into calibrated concepts via inverted key containment, FIBO or glossary packs, and clarification holds.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-2-ontology.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 1,
			total: 3,
		},
	},
	{
		slug: "ontology-unstructured-data",
		title: "Building Shared Ontologies from Unstructured Documents",
		summary:
			"How Layer-2 local parsing and Module 1B extract headings, definitions, and embedded PDF/DOCX tables into ParsedDocumentIR while masking PII before model egress.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/video/opendv-intro-poster.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 2,
			total: 3,
		},
	},
	{
		slug: "ontology-unification",
		title: "Unifying Structured and Unstructured Data into One Shared Ontology",
		summary:
			"How OverlayKnowledgeSource reconciles tabular concepts and document rules under one Step-4 MCP broker contract to drive Data Vault 2.0 synthesis and Day-2 waves.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/video/tutorials/tut-02-ontology-holds-poster.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 3,
			total: 3,
		},
	},
	{
		slug: "data-vault-modeling-antipatterns",
		title:
			"Data Vault 2.0 Modeling Anti-Patterns and How Open-DV Enforces Them",
		summary:
			"Engineering rationale and four-layer enforcement behind ONT-AP-001..005, DV-AP-001..012, and foundational AP-01..15 invariants across L1 codemods, Gate V6b, and DuckDB probes.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
	{
		slug: "data-vault-2-introduction",
		title:
			"What Is Data Vault 2.0? Why Teams Use It and How Open-DV Automates It",
		summary:
			"Introduction to Data Vault 2.0 (Hubs, Links, Satellites, 4-zone layering), why cloud data teams adopt it over 3NF and Star Schemas, and how Open-DV automates and verifies it.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-1-setup.webp",
	},
	{
		slug: "agentic-modeling-context-and-synthesis",
		title:
			"Agentic Data Vault 2.0 Modeling (Part 1): Context, Holds, and Declarative Synthesis",
		summary:
			"How Mode-2 agents profile five noisy online-retail tables, mask PII via HMAC tokens, resolve S6-02 and S6-05 human holds, and synthesize declarative DraftVaultIR JSON without authoring raw SQL.",
		publishedAt: "2026-12-08",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-2-ontology.webp",
		series: {
			id: "agentic-dv2-modeling",
			title: "Agentic Data Vault 2.0 Modeling Deep Dive",
			part: 1,
			total: 3,
		},
	},
	{
		slug: "agentic-modeling-symbolic-firewall",
		title:
			"Agentic Data Vault 2.0 Modeling (Part 2): Codemods, Anti-Patterns, and DuckDB Proofs",
		summary:
			"How deterministic L1 fixpoint codemods (Alg A.1–A.4), V6b policy alignment, and two-track :memory: DuckDB V6 proofs rewrite Attempt 1 and catch bitemporal CDC grain collisions.",
		publishedAt: "2026-12-08",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
		series: {
			id: "agentic-dv2-modeling",
			title: "Agentic Data Vault 2.0 Modeling Deep Dive",
			part: 2,
			total: 3,
		},
	},
	{
		slug: "agentic-modeling-critics-and-evolution",
		title:
			"Agentic Data Vault 2.0 Modeling (Part 3): Critics, Horizon Steering, SQL, and Wave 2",
		summary:
			"How CEGAR energy converges under V7 anti-forgery, two-pass V8 Horizon widening and S6-06 steering, deterministic 11-target SQL compilation, and additive Wave-2 evolution.",
		publishedAt: "2026-12-08",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-4-compile-seal.webp",
		series: {
			id: "agentic-dv2-modeling",
			title: "Agentic Data Vault 2.0 Modeling Deep Dive",
			part: 3,
			total: 3,
		},
	},
	{
		slug: "dv2-agent-reference-guide",
		title:
			"Data Vault 2.0 Agentic Modelling & Schema Stability Reference Guide",
		summary:
			"Complete Data Vault 2.0 reference specification covering entity types, 6-stage pre-hash canonicalization, BKCC, INV-01..06, EVO-01..08, AP-01..15, DV-STR/COL/EVO/DYN verification rules, and Algorithms A.1–A.9b.",
		publishedAt: "2026-12-08",
		author: "Eterna2",
		category: "Resources",
		source: {
			kind: "repo-doc",
			repoRelPath: "docs/DV2_AGENT_REFERENCE_GUIDE.md",
		},
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
	{
		slug: "v2-1-0-release",
		title:
			"Open-DV v2.1.0: Stage 1–3 Governance, Live Telemetry, and Bundled Agent Skills",
		summary:
			"Stage 1 async upload and OCR queue, Stage 2 100% column accountability and side-by-side glossary editor, Stage 3 live telemetry and persisted Decisions, and 4 wheel-bundled skills.",
		publishedAt: "2026-12-09",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.1.0rc1",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "architecture",
		title: "Open-DV Current System Architecture",
		summary:
			"Live CI-verified architectural overview: System Snapshot metrics, 5-layer downward DAG, 4-Stage Workbench-to-Steps-1–7 mapping, split SQLite stores, and 4 adoption surfaces.",
		publishedAt: "2026-12-09",
		author: "Eterna2",
		category: "Resources",
		source: {
			kind: "repo-doc",
			repoRelPath: "docs/ARCHITECTURE.md",
		},
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
];

import {
	AGENTIC_DV2_MODELING_POSTS,
	ONTOLOGY_DEEP_DIVE_POSTS,
} from "./blog-series-posts";

export const REPO_DOC_ALLOWLIST = [
	"docs/guide/technical-whitepaper.md",
	"docs/guide/ontology-lifecycle-glossary.md",
	"docs/DV2_AGENT_REFERENCE_GUIDE.md",
	"docs/ARCHITECTURE.md",
] as const;

export type AllowedRepoDocPath = (typeof REPO_DOC_ALLOWLIST)[number];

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
			readonly repoRelPath: AllowedRepoDocPath;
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
		"Contrast SEC 13F Asset Management (FIBO) with Healthcare EHR cold-start onboarding across four progressive parts: Core Classification Rubric (Part 1), Structured Table Profiling (Part 2), Structured-Anchored Document Enrichment (Part 3), and Governance Contradictions & Stage-3 Handoff (Part 4).",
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
	...ONTOLOGY_DEEP_DIVE_POSTS,
	...AGENTIC_DV2_MODELING_POSTS,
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
		slug: "ontology-lifecycle-glossary",
		title: "Open-DV Ontology Lifecycle Glossary",
		summary:
			"Canonical field-by-field reference defining Lifecycle terms, GraphAOntology, ConceptAttribute, Relationships vs Enumerations, 3-Tier BKCC, Domain Modes, Checks 1–5, and all 36 OntologyDelta operations.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Resources",
		source: {
			kind: "repo-doc",
			repoRelPath: "docs/guide/ontology-lifecycle-glossary.md",
		},
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-2-ontology.webp",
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
			"Open-DV v2.1.0: Generalized Document Enrichment, Stage 1–3 Governance & Bundled Skills",
		summary:
			"Generalized structured-anchored document enrichment (#269) & unified Gate V4, offline /guide?tab=glossary + TermHint, Stage 1–3 governance and live telemetry, DV 2.0 prover fixes, and 4 wheel-bundled skills.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.1.0",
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

export type BlogCategory = "Whitepaper" | "Architecture" | "Releases";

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
			readonly repoRelPath: "docs/guide/technical-whitepaper.md";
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
];

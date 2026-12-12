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
		"Contrast SEC 13F Asset Management (FIBO) with Healthcare EHR onboarding across four ByteByteGo-style architectural walkthroughs: semantic separation & four structural gates (Part 1), local profiling, privacy-preserving join discovery & calibrated matching (Part 2), table-anchored document enrichment & citation verification (Part 3), and layered precedence, contradiction firewalls & downstream handoff (Part 4).",
	"agentic-dv2-modeling":
		"Trace one 5-table online-retail dataset through a governed agentic Data Vault 2.0 pipeline across three ByteByteGo-style architectural walkthroughs: zero-PII context assembly, declarative synthesis & steward holds (Part 1), deterministic fixpoint rewrites, Dual Zero Key integrity & two-track analytical proofs (Part 2), and error-energy refinement, hash canonicalization, 4-zone SQL & Wave-2 evolution (Part 3).",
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
		slug: "v2-1-2-release",
		title:
			"Open-DV v2.1.2 Changelog: Dependency Refresh, Cache-Race Fix & Combined Monthly Dependabot",
		summary:
			"Dependency and maintenance patch release: DuckDB 2.0 / FastAPI / Pydantic / React Flow 13 upgrades, ExtractedEvidenceTree cache-race fix, Biome 2 & ARIA hardening, and combined monthly multi-ecosystem Dependabot updates.",
		publishedAt: "2026-12-12",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.1.2",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "v2-1-1-release",
		title:
			"Open-DV v2.1.1 Changelog: Cold-Start Isolation, Sharded Merge, Post-Steer V7 & OpenSSF Scorecard",
		summary:
			"Soundness & supply-chain patch release: cold-start glossary isolation, tokenized scan expansion, full Critic IR handoff, ordered sharded merge & frozen shared-hub enforcement, post-steer V7 ratchet, SECURITY.md, and OpenSSF Scorecard.",
		publishedAt: "2026-12-12",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.1.1",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "v2-1-0-release",
		title:
			"Open-DV v2.1.0 Changelog: Cross-Domain Enrichment, Stage 1–3 Governance & Bundled Skills",
		summary:
			"Engineering changelog for v2.1.0: #269 document enrichment & unified Gate V4, Stage 1–3 UI governance & /guide?tab=glossary, open-dv-py PyPI packaging with bundled skills, and #267/#265 fixes.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.1.0",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "v2-0-0-release",
		title:
			"Open-DV v2.0.0 Changelog: Clean-Sheet 5-Layer V2 Architecture, 3-Loop CEGAR & 11 Emitters",
		summary:
			"Initial V2 engineering release: 5-layer downward DAG, FIBO/glossary/unstructured grounding, 3-Loop CEGAR with DuckDB verification, 11 storage emitters, React 19 Workbench, and 84 CLI subcommands.",
		publishedAt: "2026-12-06",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.0.0",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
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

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
		"Contrast Asset Management (FIBO), Healthcare EHR (FHIR/OMOP), Manufacturing (ISA-95/GS1), Telecom (TMF SID), and SAP ERP across four ByteByteGo-style walkthroughs: 6 DomainPacks, 5 reference packs & CQ2Onto (Part 1), FastRFD/AIND, DDIC/query-log mining & Split Conformal calibration (Part 2), PII-safe document enrichment (Part 3), and Checks 1–6, Glossary reasoning & Gate V1b handoff (Part 4).",
	"agentic-dv2-modeling":
		"Trace governed agentic Data Vault 2.0 modeling across three ByteByteGo-style architectural walkthroughs: zero-PII flagged compaction, StructType/Zone-1 UNNEST & declarative BusinessRuleSatSpec (Part 1), Gate V1b, EVAL-AST-01, Link-PIT/hal_* BOMs & salted/bitemporal/CQ2SQL/MR-1..3 proofs (Part 2), and M-MAD anti-sycophancy critics, StructType Alg A.5 hashing & hardened V5/Alg A.9a locks (Part 3).",
};

export const BLOG_POSTS: readonly BlogPostEntry[] = [
	{
		slug: "technical-whitepaper",
		title: "Open-DV V2 Technical Whitepaper",
		summary:
			"Executive & architectural specification of Three-Graph Separation, 5-Layer DAG, BKCC key scoping, 3-Loop CEGAR proving, 13 Lock-In Constraints, 6-Pillar Quality Scoring, Day-2 evolution, and 11 compilation targets.",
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
		slug: "enterprise-100k-table-scaling-and-federation",
		title:
			"Scaling Open-DV to 100,000+ Tables: Merkle Storage, Delta Waves & Federated Conformance",
		summary:
			"Illustrated Then (v2.3.0) vs. Now (v2.4.0) walkthrough with three SVG diagrams covering Merkle JCS persistence, O(V+E) clustering, 2-phase Stage 3A/3B delta overlays, micro-batched DuckDB V6, Git Conformance Packs, vw_port_* views, and key architectural tradeoffs.",
		publishedAt: "2026-12-19",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
	{
		slug: "end-to-end-reasoning-across-stages",
		title:
			"How Multi-Stage Reasoning Builds a Robust Data Vault 2.0 Model: From Raw Sources to Wave Seal",
		summary:
			"End-to-end architectural walkthrough with an interactive 6-stage explorer showing why each reasoning strategy—empirical profiling, ontology grounding, L1 defaults, DuckDB CEGAR proofs, advisory CON-* scoring, and pure AST emitters—lives at its exact stage.",
		publishedAt: "2026-12-16",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
	{
		slug: "vault-lock-in-constraints-and-scoring",
		title:
			"Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8: Evaluating Data Vault 2.0 Before Wave Seal",
		summary:
			"Illustrated plain-English walkthrough of all 13 Data Vault lock-in constraints (CON-HUB/LNK/SAT/TYP-*, Blast Radius tiers, EVO-01..08 guarantees), scale-invariant 6-pillar scoring with Blocker Caps & PatchSimulator, and anchored Horizon V8 promotion.",
		publishedAt: "2026-12-16",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-3-vault-proof.webp",
	},
	{
		slug: "data-vault-modeling-antipatterns",
		title:
			"Data Vault 2.0 Modeling Anti-Patterns and How Open-DV Enforces Them",
		summary:
			"Engineering rationale and multi-layer enforcement behind ONT-AP-001..006, Gate V1b (DV-STR-018..023), EVAL-AST-01, DV-AP-001..012, and foundational AP-01..15 invariants across L1 codemods, M-MAD/V6b, V5 locks, and DuckDB probes.",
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
			"Canonical field-by-field reference defining Lifecycle terms, GraphAOntology, CompetencyQuestionSpec, ConceptAttribute, Relationships vs Enumerations, 3-Tier BKCC, DomainPacks & Split Conformal Prediction, FastRFD/AIND, Checks 1–6, and all 36 OntologyDelta operations.",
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
		slug: "v2-4-0-release",
		title:
			"Open-DV v2.4.0 Changelog: 100k-Table Scaling, Merkle Storage, Delta Waves & Enterprise Federation",
		summary:
			"Release v2.4.0 delivering Phase 1A Merkle JCS persistence & 1 GiB streaming .opendv.zip archives, Phase 1B 5,000-table scaling with conditional Stage 3A/3B & dirty-cone wave overlays, Phase 1C Git Conformance Packs & vw_port_* views, and :8420 LOD virtualization.",
		publishedAt: "2026-12-19",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.4.0",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "v2-3-0-release",
		title:
			"Open-DV v2.3.0 Changelog: Lock-In Constraints, 6-Pillar Model Scoring, Horizon V8 & Multi-Stage Defaults",
		summary:
			"Release v2.3.0 introducing standalone Lock-In Constraints (CON-*, EVO-01..08), scale-invariant 6-Pillar Model Quality Scoring with PatchSimulator, anchored Horizon V8 & Pre-Seal Brief, L1 esat_sal_* crosswalk defaults, and plain-English Stage-3 UI explainers.",
		publishedAt: "2026-12-16",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.3.0",
		ogImage: "/video/opendv-intro-poster.webp",
	},
	{
		slug: "v2-2-0-release",
		title:
			"Open-DV v2.2.0 Changelog: Multi-Domain Packs, Forward V1b, Empirical Discovery, Conformal Calibration, CQ2SQL & M-MAD Critics",
		summary:
			"Major V2 release introducing 6 pluggable DomainPacks (29 validators), 5 JCS reference packs, FastRFD/AIND/query-log discovery, Split Conformal calibration, CQ2Onto->CQ2SQL, Gate V1b, M-MAD critics, StructType/Link-PIT/hal_* BOMs, BusinessRuleSatSpec, and the 5-domain evaluation matrix.",
		publishedAt: "2026-12-13",
		author: "Eterna2",
		category: "Releases",
		source: { kind: "local" },
		lifecycle: "point-in-time",
		openDvVersion: "v2.2.0",
		ogImage: "/video/opendv-intro-poster.webp",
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

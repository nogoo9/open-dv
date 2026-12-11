import type { BlogPostEntry } from "./blog-data";

export const ONTOLOGY_DEEP_DIVE_POSTS: readonly BlogPostEntry[] = [
	{
		slug: "ontology-concepts-attributes-enums",
		title:
			"Concepts vs. Attributes vs. Enumerations vs. Links: Ontology Modeling Before SQL",
		summary:
			"A practical decision rubric contrasting SEC 13F Financial and Healthcare EHR schemas: when fields belong in Hubs, Satellites, Z0 enumerations, or role-playing Links under #269 Data-First enforcement.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-2-ontology.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 1,
			total: 4,
		},
	},
	{
		slug: "ontology-from-structured-tables",
		title:
			"Structured Table Profiling, Composite Keys, and Calibrated Grounding",
		summary:
			"How local Graph B profiling computes pre-masking ColumnShapeStats, salted arity 2–4 PK/FK overlaps, and 5-channel Logit-Normal calibration across FIBO, Glossary, and Cold-Start domain modes.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/screenshots/stage-2-ontology.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 2,
			total: 4,
		},
	},
	{
		slug: "ontology-enriching-unstructured-docs",
		title: "Structured-Anchored Document Enrichment and Unified Gate V4",
		summary:
			"How Open-DV v2.1.0 replaces blind prose chunking with deterministic DocumentBlockIndex soft pooling, Mod-97 IBAN/chat-split PII guards, bounded retrieval, and unified Layer-2 Gate V4.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/video/opendv-intro-poster.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 3,
			total: 4,
		},
	},
	{
		slug: "ontology-governance-steward-handoff",
		title:
			"Overlay Precedence, Contradiction Checks, Steward Control, and Stage-3 Handoff",
		summary:
			"How OverlayKnowledgeSource, Checks 1–5 contradictions, --steward-control tiers, 100% column accountability, 36-op CAS commits, and _compact_ont() connect Stage 2 cleanly to Data Vault synthesis.",
		publishedAt: "2026-12-11",
		author: "Eterna2",
		category: "Architecture",
		source: { kind: "local" },
		lifecycle: "evergreen",
		ogImage: "/video/tutorials/tut-02-ontology-holds-poster.webp",
		series: {
			id: "ontology-deep-dive",
			title: "Ontology Construction Deep Dive",
			part: 4,
			total: 4,
		},
	},
];

export const AGENTIC_DV2_MODELING_POSTS: readonly BlogPostEntry[] = [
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
];

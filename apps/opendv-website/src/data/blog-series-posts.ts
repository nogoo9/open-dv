import type { BlogPostEntry } from "./blog-data";

export const ONTOLOGY_DEEP_DIVE_POSTS: readonly BlogPostEntry[] = [
	{
		slug: "ontology-concepts-attributes-enums",
		title:
			"Concepts, Attributes, Enumerations & Links: Modeling Business Meaning Before SQL",
		summary:
			"Walk through real Asset Management tables and Healthcare EHR feeds to see how a Semantic Graph separates core Concepts, descriptive Attributes, reference Enumerations, and role-playing Links before generating any warehouse SQL.",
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
			"Structured Profiling, Privacy-Preserving Join Discovery & Calibrated Grounding",
		summary:
			"Trace real columns from local pre-masking shape profiling and salted overlap discovery through five-signal calibrated matching, deterministic projection, and domain onboarding modes.",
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
		title:
			"Structured-Anchored Document Enrichment, Soft Pooling & Verifiable Citations",
		summary:
			"Follow a wide 31-column ESG table and custody policy documents through local scan gating, table-anchored block retrieval, PII isolation, and verbatim citation verification.",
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
			"Layered Precedence, Contradiction Firewalls, Steward Control & Downstream Handoff",
		summary:
			"Trace layered vocabulary precedence, prose-vs.-schema contradiction firewalls, tiered steward approval, atomic commits, compact modeling handoff, and additive evolution.",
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
			"Trace a 5-table online-retail dataset through zero-PII context assembly, pre-synthesis architectural surveys, declarative IR generation, waiver anti-forgery, and human-in-the-loop holds.",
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
			"Agentic Data Vault 2.0 Modeling (Part 2): Fixpoint Rewrites, Anti-Patterns, and Proofs",
		summary:
			"Walk through deterministic fixpoint rewrites, Dual Zero Key referential safety, auto-generated Point-in-Time bridges, policy auditing, and two-track in-memory analytical proofs.",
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
			"Agentic Data Vault 2.0 Modeling (Part 3): Critics, Hash Canonicalization, SQL & Evolution",
		summary:
			"Follow error-energy convergence, semantic readiness critics, cross-dialect hash canonicalization, 4-zone Data Vault SQL architecture, and non-breaking Wave-2 schema evolution.",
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

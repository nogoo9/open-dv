import type { BlogPostEntry } from "./blog-data";

export const ONTOLOGY_DEEP_DIVE_POSTS: readonly BlogPostEntry[] = [
	{
		slug: "ontology-concepts-attributes-enums",
		title:
			"Concepts, Attributes, Enumerations & Links: Modeling Business Meaning Before SQL",
		summary:
			"Walk through real Asset Management, Healthcare, Manufacturing, Telecom, and SAP ERP feeds to see how 6 DomainPacks, 5 JCS reference packs, and CQ2Onto separate Concepts, Attributes, Enumerations, and Links before generating warehouse SQL.",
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
			"Trace real columns from 29 local validators, FastRFD key discovery, sentinel-filtered AIND composite joins, SAP DDIC/query-log mining, and HybridRecallIndex + Split Conformal calibration through deterministic projection across 5 reference packs.",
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
			"Follow wide tables and domain prose across all 5 industry verticals through local scan gating, AcronymContextGuardSpec table-anchored retrieval, PII-gated enum isolation, and verbatim citation verification.",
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
			"Trace layered vocabulary precedence, GlossaryKnowledgeSource DAG/validator reasoning, Checks 1–6 contradiction firewalls (including relationship containment), steward control, CAS commits, and Stage-3 Gate V1b + CQ2Onto handoff.",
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
			"Trace online-retail and nested payload modeling through zero-PII flagged compaction, pre-synthesis architectural surveys, declarative StructType/Zone-1 UNNEST and BusinessRuleSatSpec IR, waiver anti-forgery, and steward holds.",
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
			"Walk through deterministic fixpoint rewrites, Link-PITs and recursive hal_* BOM bridges, Gate V1b forward alignment, EVAL-AST-01, and hardened DuckDB proofs (salted RI, bitemporal restatements, CQ2SQL, and MR-1..3).",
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
			"Follow error-energy convergence, M-MAD anti-sycophancy critics and >80-entity cluster partitioning, StructType RFC 8785 Alg A.5 hashing across 11 targets, and hardened Wave-2 V5 grain/type locks + Alg A.9a guards.",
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

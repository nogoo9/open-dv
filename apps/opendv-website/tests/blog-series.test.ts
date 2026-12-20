import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { BLOG_POSTS, BLOG_SERIES_INTROS } from "../src/data/blog-data";
import { loadPublishedBlogPosts } from "../src/lib/blog-loader";
import { BlogPostPage } from "../src/pages/BlogPostPage";

describe("Open-DV multi-part blog series invariants", () => {
	test("registers keyed series intros and contiguous parts for both 4-part and 3-part series", () => {
		const posts = loadPublishedBlogPosts();
		const bySeries = new Map<string, typeof posts>();
		for (const post of posts) {
			const sid = post.entry.series?.id;
			if (!sid) continue;
			const list = bySeries.get(sid) ?? [];
			list.push(post);
			bySeries.set(sid, list);
		}

		expect([...bySeries.keys()].sort()).toEqual([
			"agentic-dv2-modeling",
			"ontology-deep-dive",
		]);
		expect(
			BLOG_SERIES_INTROS["ontology-deep-dive"]?.trim().length ?? 0,
		).toBeGreaterThan(20);
		expect(
			BLOG_SERIES_INTROS["agentic-dv2-modeling"]?.trim().length ?? 0,
		).toBeGreaterThan(20);

		const ontParts = (bySeries.get("ontology-deep-dive") ?? [])
			.map((p) => p.entry.series?.part ?? 0)
			.sort((a, b) => a - b);
		expect(ontParts).toEqual([1, 2, 3, 4]);

		const o1 = posts.find(
			(p) => p.entry.slug === "ontology-concepts-attributes-enums",
		);
		const o2 = posts.find(
			(p) => p.entry.slug === "ontology-from-structured-tables",
		);
		const o3 = posts.find(
			(p) => p.entry.slug === "ontology-enriching-unstructured-docs",
		);
		const o4 = posts.find(
			(p) => p.entry.slug === "ontology-governance-steward-handoff",
		);
		expect([o1, o2, o3].every((p) => p?.ast.hasYoutubeEmbeds === false)).toBe(
			true,
		);
		expect(o4?.ast.hasYoutubeEmbeds).toBe(true);

		const modParts = (bySeries.get("agentic-dv2-modeling") ?? [])
			.map((p) => p.entry.series?.part ?? 0)
			.sort((a, b) => a - b);
		expect(modParts).toEqual([1, 2, 3]);

		const m1 = posts.find(
			(p) => p.entry.slug === "agentic-modeling-context-and-synthesis",
		);
		const m2 = posts.find(
			(p) => p.entry.slug === "agentic-modeling-symbolic-firewall",
		);
		const m3 = posts.find(
			(p) => p.entry.slug === "agentic-modeling-critics-and-evolution",
		);
		expect(m1?.ast.hasYoutubeEmbeds).toBe(false);
		expect(m2?.ast.hasYoutubeEmbeds).toBe(false);
		expect(m3?.ast.hasYoutubeEmbeds).toBe(true);
		expect([m1, m2, m3].every((p) => p?.ast.hasMermaid === false)).toBe(true);

		const glossary = posts.find(
			(p) => p.entry.slug === "ontology-lifecycle-glossary",
		);
		expect(glossary?.entry.category).toBe("Resources");
		expect(glossary?.ast.chapters.length).toBeGreaterThanOrEqual(8);

		const rel230 = posts.find((p) => p.entry.slug === "v2-3-0-release");
		const rel220 = posts.find((p) => p.entry.slug === "v2-2-0-release");
		const rel212 = posts.find((p) => p.entry.slug === "v2-1-2-release");
		const rel211 = posts.find((p) => p.entry.slug === "v2-1-1-release");
		const rel210 = posts.find((p) => p.entry.slug === "v2-1-0-release");
		const rel200 = posts.find((p) => p.entry.slug === "v2-0-0-release");
		expect(rel230?.entry.category).toBe("Releases");
		expect(rel230?.entry.lifecycle).toBe("point-in-time");
		expect(rel220?.entry.category).toBe("Releases");
		expect(rel220?.entry.lifecycle).toBe("point-in-time");
		expect(rel212?.entry.category).toBe("Releases");
		expect(rel212?.entry.lifecycle).toBe("point-in-time");
		expect(rel211?.entry.category).toBe("Releases");
		expect(rel211?.entry.lifecycle).toBe("point-in-time");
		expect(rel210?.entry.category).toBe("Releases");
		expect(rel210?.entry.lifecycle).toBe("point-in-time");
		expect(rel200?.entry.category).toBe("Releases");
		expect(rel200?.entry.lifecycle).toBe("point-in-time");

		const constraintsPost = posts.find(
			(p) => p.entry.slug === "vault-lock-in-constraints-and-scoring",
		);
		expect(constraintsPost?.entry.category).toBe("Architecture");
		expect(constraintsPost?.entry.lifecycle).toBe("evergreen");
		expect(constraintsPost?.ast.hasMermaid).toBe(false);

		const e2eReasoningPost = posts.find(
			(p) => p.entry.slug === "end-to-end-reasoning-across-stages",
		);
		expect(e2eReasoningPost?.entry.category).toBe("Architecture");
		expect(e2eReasoningPost?.entry.lifecycle).toBe("evergreen");
		expect(BLOG_POSTS).toHaveLength(23);
		const rel240 = posts.find((p) => p.entry.slug === "v2-4-0-release");
		expect(rel240?.entry.category).toBe("Releases");
		expect(rel240?.entry.lifecycle).toBe("point-in-time");
		const scalingPost = posts.find(
			(p) => p.entry.slug === "enterprise-100k-table-scaling-and-federation",
		);
		expect(scalingPost?.entry.category).toBe("Architecture");
		expect(scalingPost?.entry.lifecycle).toBe("evergreen");
		expect(scalingPost?.ast.hasMermaid).toBe(false);
		if (!scalingPost) {
			throw new Error(
				"Missing enterprise-100k-table-scaling-and-federation post",
			);
		}
		const scalingHtml = renderToStaticMarkup(
			createElement(BlogPostPage, {
				post: scalingPost,
				allPosts: posts,
				basePath: "/open-dv",
			}),
		);
		expect(scalingHtml).toContain("then-vs-now-100k-architecture.svg");
		expect(scalingHtml).toContain("stage3-merkle-delta-and-micro-v6.svg");
		expect(scalingHtml).toContain(
			"federated-conformance-and-logical-ports.svg",
		);
		if (!e2eReasoningPost) {
			throw new Error("Missing end-to-end-reasoning-across-stages post");
		}
		const e2eHtml = renderToStaticMarkup(
			createElement(BlogPostPage, {
				post: e2eReasoningPost,
				allPosts: posts,
				basePath: "/open-dv",
			}),
		);
		expect(e2eHtml).toContain('id="stage-reasoning-explorer"');
		expect([...e2eHtml.matchAll(/role="tab"/g)].length).toBe(6);
		expect([...e2eHtml.matchAll(/role="tabpanel"/g)].length).toBe(6);
		expect(e2eHtml).toContain("multi-stage-reasoning-pipeline.svg");
		expect(e2eHtml).toContain("stage-placement-decision-matrix.svg");
	});
});

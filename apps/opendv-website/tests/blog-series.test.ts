import { describe, expect, test } from "bun:test";
import { BLOG_POSTS, BLOG_SERIES_INTROS } from "../src/data/blog-data";
import { loadPublishedBlogPosts } from "../src/lib/blog-loader";

describe("Open-DV multi-part blog series invariants", () => {
	test("registers keyed series intros and contiguous parts for both 3-part series", () => {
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
		for (const [seriesId, group] of bySeries) {
			expect(BLOG_SERIES_INTROS[seriesId]?.trim().length ?? 0).toBeGreaterThan(
				20,
			);
			const parts = group
				.map((p) => p.entry.series?.part ?? 0)
				.sort((a, b) => a - b);
			expect(parts).toEqual([1, 2, 3]);
		}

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
		expect(BLOG_POSTS).toHaveLength(12);
	});
});

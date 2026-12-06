import { describe, expect, test } from "bun:test";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { compileGuideMarkdown } from "../../../web/src/build-static";
import type { BlogPostEntry } from "../src/data/blog-data";
import { SITE_META } from "../src/data/site-data";
import { compileBlogMarkdown } from "../src/lib/blog-compiler";
import {
	comparePep440,
	loadPublishedBlogPosts,
	parsePep440Tuple,
} from "../src/lib/blog-loader";
import { validateAndMeasurePublicImage } from "../src/lib/image-meta";
import {
	buildRedirectHtml,
	buildRssXml,
	buildSitemapXml,
} from "../src/lib/site-artifacts";
import { resolveOpenDvVersion } from "../src/lib/version";

const APP_ROOT = resolve(import.meta.dir, "..");
const REPO_ROOT = resolve(APP_ROOT, "../..");
const PUBLIC_DIR = join(APP_ROOT, "public");

describe("Open-DV Engineering Blog libraries", () => {
	test("whitepaper compiler matches web/ compileGuideMarkdown and extracts heroLead once", () => {
		const wpPath = join(REPO_ROOT, "docs", "guide", "technical-whitepaper.md");
		const raw = readFileSync(wpPath, "utf-8");
		const upstream = compileGuideMarkdown(raw, {
			strictDiagrams: true,
			strictLocalAssets: true,
		});
		const blog = compileBlogMarkdown(raw, {
			publicDir: PUBLIC_DIR,
			sourceKind: "repo-doc",
		});

		expect(blog.toc).toEqual(upstream.toc);
		expect(blog.blocks).toEqual(upstream.blocks);
		expect(blog.heroTitle).toBe(upstream.title);
		expect(blog.heroLead).toBeTruthy();
		expect(blog.chapters.length).toBeGreaterThanOrEqual(8);
		expect(blog.preamble.some((b) => b.kind === "blockquote")).toBe(true);
		expect(blog.preamble.some((b) => b.kind === "paragraph")).toBe(false);
		expect(blog.hasYoutubeEmbeds).toBe(false);
		expect(blog.readingTimeMinutes).toBeGreaterThan(5);
	});

	test("handles images, [youtube:<key>], fenced/inline backticks, and fail-closed errors", () => {
		const ytMap = { "tut-02-ontology-holds": "RthGCJ3mSUQ", empty: "" };
		const good = compileBlogMarkdown(
			[
				"# Demo",
				"",
				"Intro prose mentioning `[youtube:bad]` and `![alt](https://bad.com/x.png)` inline.",
				"",
				"```markdown",
				"![ignored](https://example.com/x.png)",
				"[youtube:not-validated]",
				"[diagram:__blog_media_0]",
				"```",
				"",
				'![Ontology view](/screenshots/stage-2-ontology.webp "Stage 2 caption")',
				"",
				"## Chapter One",
				"",
				"[youtube:tut-02-ontology-holds]",
			].join("\n"),
			{ publicDir: PUBLIC_DIR, sourceKind: "local", youtubeMap: ytMap },
		);
		expect(good.hasYoutubeEmbeds).toBe(true);
		expect(good.preamble.some((b) => b.kind === "image")).toBe(true);
		expect(good.chapters[0]?.blocks.some((b) => b.kind === "youtube")).toBe(
			true,
		);

		const badCases = [
			"Inline image ![x](/screenshots/stage-2-ontology.webp) fails.",
			"![   ](/screenshots/stage-2-ontology.webp)",
			"![]('/screenshots/stage-2-ontology.webp')",
			"> ![quoted](/screenshots/stage-2-ontology.webp)",
			"> [youtube:tut-02-ontology-holds]",
			"[youtube:tut-02-ontology-holds | /video/x.webp | old syntax]",
			"[youtube:missing-key]",
			"[youtube:empty]",
			"[diagram:__blog_media_0]",
			"See [mail](mailto:test@example.com).",
			"See [rel](../other.md).",
			"![remote](https://cdn.example.com/a.webp)",
		];
		for (const md of badCases) {
			expect(() =>
				compileBlogMarkdown(md, {
					publicDir: PUBLIC_DIR,
					sourceKind: "local",
					youtubeMap: ytMap,
				}),
			).toThrow();
		}
	});

	test("image-meta enforces root containment, raster allowSvg=false, and SVG dimensions", () => {
		const tmpPub = join(APP_ROOT, ".tmp-pub-img");
		mkdirSync(join(tmpPub, "images"), { recursive: true });
		try {
			const svgContent =
				'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50" width="100" height="50"></svg>';
			writeFileSync(join(tmpPub, "images", "ok.svg"), svgContent);
			writeFileSync(
				join(tmpPub, "images", "nodims.svg"),
				'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"></svg>',
			);
			expect(validateAndMeasurePublicImage(tmpPub, "/images/ok.svg")).toEqual({
				webPath: "/images/ok.svg",
				ext: ".svg",
				bytes: Buffer.byteLength(svgContent, "utf-8"),
				width: 100,
				height: 50,
			});
			expect(() =>
				validateAndMeasurePublicImage(tmpPub, "/images/ok.svg", {
					allowSvg: false,
				}),
			).toThrow();
			expect(() =>
				validateAndMeasurePublicImage(tmpPub, "/images/nodims.svg"),
			).toThrow();
			expect(() =>
				validateAndMeasurePublicImage(tmpPub, "/images/../secrets.svg"),
			).toThrow();
			expect(() =>
				validateAndMeasurePublicImage(tmpPub, "/images/missing.svg"),
			).toThrow();
			expect(() =>
				validateAndMeasurePublicImage(tmpPub, "/images/ok.svg", {
					maxSvgBytes: 10,
				}),
			).toThrow();
		} finally {
			rmSync(tmpPub, { recursive: true, force: true });
		}
	});

	test("version.ts & blog-loader enforce TOML bounds, PEP-440 ordering, and validation", () => {
		const ver = resolveOpenDvVersion();
		expect(ver).toBe("v2.0.0");
		expect(SITE_META.version).toBe(ver);
		expect(parsePep440Tuple("v2.1.0rc1")).toEqual([2, 1, 0, 2, 1]);
		expect(comparePep440("v2.1.0a1", "v2.1.0rc1")).toBeLessThan(0);
		expect(comparePep440("v2.1.0rc1", "v2.1.0")).toBeLessThan(0);

		const tmpBlog = join(APP_ROOT, ".tmp-blog-content");
		mkdirSync(tmpBlog, { recursive: true });
		try {
			writeFileSync(join(tmpBlog, "rel-old.md"), "# Old\n\nSnapshot body.\n");
			writeFileSync(join(tmpBlog, "rel-future.md"), "# Future\n\nBody.\n");
			const relOk: BlogPostEntry = {
				slug: "rel-old",
				title: "Release 1.9.0",
				summary: "Summary",
				publishedAt: "2026-11-01",
				author: "Eterna2",
				category: "Releases",
				source: { kind: "local" },
				lifecycle: "point-in-time",
				openDvVersion: "v1.9.0",
			};
			const loaded = loadPublishedBlogPosts({
				posts: [relOk],
				blogDir: tmpBlog,
			});
			expect(loaded).toHaveLength(1);

			expect(() =>
				loadPublishedBlogPosts({
					posts: [{ ...relOk, slug: "rel-future", openDvVersion: "v9.0.0" }],
					blogDir: tmpBlog,
				}),
			).toThrow();
			expect(() =>
				loadPublishedBlogPosts({
					posts: [{ ...relOk, publishedAt: "2026-02-30" }],
					blogDir: tmpBlog,
				}),
			).toThrow();
			expect(() =>
				loadPublishedBlogPosts({
					posts: [
						{
							...relOk,
							category: "Architecture",
							lifecycle: "point-in-time",
							openDvVersion: undefined,
							commitHash: undefined,
						},
					],
					blogDir: tmpBlog,
				}),
			).toThrow();
			expect(() =>
				loadPublishedBlogPosts({
					posts: [{ ...relOk, slug: "Bad_Slug" }],
					blogDir: tmpBlog,
				}),
			).toThrow();
			expect(() =>
				loadPublishedBlogPosts({
					posts: [{ ...relOk, openDvVersion: "2.0-final" }],
					blogDir: tmpBlog,
				}),
			).toThrow();
		} finally {
			rmSync(tmpBlog, { recursive: true, force: true });
		}
	});

	test("site-artifacts emit chronological RSS, script-free redirects, and sitemap", () => {
		const posts = loadPublishedBlogPosts();
		const basePost = posts[0];
		if (!basePost) throw new Error("Expected baseline whitepaper post");
		const newerMock = {
			...basePost,
			entry: {
				...basePost.entry,
				slug: "newer-post",
				title: "Newer & Better",
				featured: false,
				publishedAt: "2026-12-07",
			},
			urlPath: "/blog/newer-post/",
		};
		const rss = buildRssXml([basePost, newerMock], { basePath: "/open-dv" });
		expect(rss).toContain('xmlns:atom="http://www.w3.org/2005/Atom"');
		expect(rss).toContain("https://nogoo9.github.io/open-dv/blog/rss.xml");
		expect(rss.indexOf("Newer &amp; Better")).toBeLessThan(
			rss.indexOf("Open-DV V2 Technical Whitepaper"),
		);
		expect(rss).toContain("<pubDate>Mon, 07 Dec 2026 00:00:00 GMT</pubDate>");

		const redirect = buildRedirectHtml({
			fromPath: "/guide/",
			toPath: "/blog/technical-whitepaper/",
			title: "Redirecting...",
			basePath: "/open-dv",
		});
		expect(redirect).toContain('content="noindex, follow"');
		expect(redirect).toContain('url=/open-dv/blog/technical-whitepaper/"');
		expect(redirect).toContain(
			'<link rel="canonical" href="https://nogoo9.github.io/open-dv/blog/technical-whitepaper/"/>',
		);
		expect(redirect).not.toContain("<script");

		const sitemap = buildSitemapXml(
			[
				{
					path: "/blog/",
					lastmod: "2026-12-06",
					changefreq: "weekly",
					priority: "0.9",
				},
			],
			{ basePath: "/" },
		);
		expect(sitemap).toContain("<loc>https://opendv.nogoo9.xyz/blog/</loc>");
	});
});

import { beforeAll, describe, expect, test } from "bun:test";
import {
	existsSync,
	readdirSync,
	readFileSync,
	rmSync,
	statSync,
} from "node:fs";
import { join, resolve } from "node:path";
import {
	compileGuideMarkdown,
	splitPipeRow,
} from "../../../web/src/build-static";
import { type BuildSiteResult, buildSite } from "../src/build";
import { BLOG_POSTS } from "../src/data/blog-data";
import { WORKBENCH_TUTORIALS } from "../src/data/walkthrough-data";
import youtubeIds from "../src/data/youtube-ids.json";

const APP_ROOT = resolve(import.meta.dir, "..");
const DIST_DIR = join(APP_ROOT, "dist");
const BASE_PATH = "/open-dv";
const SKIP_DIRS = new Set(["node_modules", "dist"]);
const CHAR_LIMIT = 12_000;
const HYDRATE_MAX_BYTES = 15_360;

const REQUIRED_FILES = [
	".nojekyll",
	"CNAME",
	"index.html",
	"tutorials/index.html",
	"blog/index.html",
	"blog/rss.xml",
	"about/index.html",
	"404.html",
	"guide/index.html",
	"walkthrough/index.html",
	"sitemap.xml",
	"robots.txt",
	"favicon.svg",
	"assets/site.css",
	"assets/hydrate.js",
	"video/opendv-intro-en.vtt",
	"video/opendv-intro-en.srt",
	"video/opendv-intro-poster.webp",
	"screenshots/stage-1-setup.webp",
	"screenshots/stage-2-ontology.webp",
	"screenshots/stage-3-vault-proof.webp",
	"screenshots/stage-4-compile-seal.webp",
] as const;

const DRIFT_PATTERNS: readonly RegExp[] = [
	/opendv\.mcp_server/,
	/TIER_3_LOCAL_SOURCE/,
	/bronze\.stg_/,
	/\bpypdf\b/i,
	/PII\s+DV-AP-007/,
];

let buildResult: BuildSiteResult;

const readDist = (...parts: string[]): string =>
	readFileSync(join(DIST_DIR, ...parts), "utf-8");

function walkFiles(dir: string): string[] {
	if (!existsSync(dir)) return [];
	const out: string[] = [];
	for (const entry of readdirSync(dir, { withFileTypes: true })) {
		const full = join(dir, entry.name);
		if (entry.isDirectory() && !SKIP_DIRS.has(entry.name)) {
			out.push(...walkFiles(full));
		} else if (entry.isFile()) {
			out.push(full);
		}
	}
	return out.sort();
}

function collectUrls(html: string): string[] {
	const urls: string[] = [];
	for (const m of html.matchAll(
		/\b(?:href|src|poster|data-lightbox-image)="([^"]*)"/gi,
	)) {
		if (m[1] !== undefined) urls.push(m[1]);
	}
	return urls;
}

function collectIdsAndCheckDuplicates(html: string): Set<string> {
	const raw = [...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1] ?? "");
	const unique = new Set(raw);
	expect(raw.length).toBe(unique.size);
	return unique;
}

function assertRouteUrls(
	urls: readonly string[],
	pageIds: ReadonlySet<string>,
	idsByRoute: Readonly<Record<string, ReadonlySet<string>>>,
): void {
	for (const url of urls) {
		if (/^(?:https?:|mailto:|data:|\/\/)/i.test(url)) continue;
		if (url.startsWith("#")) {
			expect(pageIds.has(url.slice(1))).toBe(true);
			continue;
		}
		const [rawPath = "", hashPart] = url.split("#");
		const [pathOnly = ""] = rawPath.split("?");
		expect(pathOnly.startsWith(`${BASE_PATH}/`)).toBe(true);
		const rel = pathOnly.slice(BASE_PATH.length + 1);
		const target =
			rel === "" || rel.endsWith("/")
				? join(DIST_DIR, rel, "index.html")
				: join(DIST_DIR, rel);
		expect(existsSync(target)).toBe(true);
		if (hashPart) {
			const routeKey = rel === "" ? "/" : `/${rel}`;
			const routeIds = idsByRoute[routeKey];
			expect(routeIds?.has(hashPart)).toBe(true);
		}
	}
}

beforeAll(async () => {
	buildResult = await buildSite({ basePath: BASE_PATH });
});

describe("@opendv/website static build & invariants", () => {
	test("emits all routes, blog posts, posters, hydrate.js < 15,360 B, and zero video binaries", () => {
		expect(buildResult.basePath).toBe(BASE_PATH);
		expect(existsSync(join(DIST_DIR, "tour"))).toBe(false);

		for (const rel of REQUIRED_FILES) {
			const p = join(DIST_DIR, rel);
			expect(existsSync(p)).toBe(true);
			if (rel !== ".nojekyll") expect(statSync(p).size).toBeGreaterThan(0);
		}
		for (const post of BLOG_POSTS) {
			expect(existsSync(join(DIST_DIR, "blog", post.slug, "index.html"))).toBe(
				true,
			);
		}

		const fonts = readdirSync(join(DIST_DIR, "fonts")).filter((f) =>
			f.endsWith(".woff2"),
		);
		expect(fonts).toHaveLength(4);
		expect(statSync(join(DIST_DIR, "assets", "hydrate.js")).size).toBeLessThan(
			HYDRATE_MAX_BYTES,
		);
		const publicFiles = walkFiles(join(APP_ROOT, "public"));
		expect(publicFiles.filter((f) => /\.(?:mp4|mov|webm)$/i.test(f))).toEqual(
			[],
		);
		expect(
			publicFiles.filter((f) => f.toLowerCase().endsWith(".html")),
		).toEqual([]);
		for (const svgPath of publicFiles.filter((f) =>
			f.toLowerCase().endsWith(".svg"),
		)) {
			const svgRaw = readFileSync(svgPath, "utf-8").replaceAll(
				'xmlns="http://www.w3.org/2000/svg"',
				"",
			);
			expect(svgRaw).not.toMatch(/https?:\/\//i);
		}
		expect(
			walkFiles(DIST_DIR).filter((f) => /\.(?:mp4|mov|webm)$/i.test(f)),
		).toEqual([]);

		expect(WORKBENCH_TUTORIALS).toHaveLength(7);
		for (const tut of WORKBENCH_TUTORIALS) {
			for (const p of [tut.posterPath, tut.vttPath, tut.srtPath]) {
				const fp = join(DIST_DIR, p.replace(/^\//, ""));
				expect(existsSync(fp)).toBe(true);
				expect(statSync(fp).size).toBeGreaterThan(0);
			}
		}
	});

	test("keeps every TS/TSX file < 12,000 chars, zero .py files, and zero innerHTML", () => {
		const pyFiles = walkFiles(APP_ROOT).filter((f) => f.endsWith(".py"));
		expect(pyFiles).toEqual([]);

		for (const dir of ["src", "tests", "e2e"]) {
			for (const file of walkFiles(join(APP_ROOT, dir))) {
				if (file.endsWith(".ts") || file.endsWith(".tsx")) {
					const raw = readFileSync(file, "utf-8");
					expect(raw.length).toBeLessThan(CHAR_LIMIT);
					if (dir === "src") {
						expect(raw).not.toMatch(
							/\binnerHTML\b|\bdangerouslySetInnerHTML\b/,
						);
					}
				}
			}
		}
	});

	test("validates sitemap.xml, redirects, URLs, CSP parity, and lifecycle-scoped drift", () => {
		const sitemap = readDist("sitemap.xml");
		expect(sitemap).toContain(
			'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
		);
		expect(sitemap).toContain("/tutorials/</loc>");
		expect(sitemap).toContain("/blog/</loc>");
		expect(sitemap).toContain("/blog/technical-whitepaper/</loc>");
		expect(sitemap).toContain("/about/</loc>");
		expect(sitemap).toContain("<lastmod>");
		expect(sitemap).not.toContain("/guide/</loc>");
		expect(sitemap).not.toContain("/walkthrough/</loc>");

		const homeHtml = readDist("index.html");
		const tutHtml = readDist("tutorials", "index.html");
		const blogHtml = readDist("blog", "index.html");
		const aboutHtml = readDist("about", "index.html");
		const notFoundHtml = readDist("404.html");
		const wpHtml = readDist("blog", "technical-whitepaper", "index.html");
		expect(homeHtml).toContain("ellipse");
		expect(readDist("favicon.svg")).toContain("ellipse");
		expect(tutHtml).toContain("Showing 7 of 7 tutorials");
		for (const tut of WORKBENCH_TUTORIALS) {
			expect(tutHtml).toContain(`data-tutorial-card="${tut.id}"`);
			const ytId = (youtubeIds as Record<string, string>)[tut.id];
			expect(ytId).toMatch(/^[A-Za-z0-9_-]{11}$/);
			expect(tutHtml).toContain(`data-youtube-id="${ytId}"`);
		}
		expect(aboutHtml).toContain('data-team-card="bibi"');
		expect(wpHtml).toContain("DV-AP-007");
		expect(blogHtml).toContain('data-blog-section="releases"');
		expect(blogHtml).toContain('href="/open-dv/blog/v2-2-0-release/"');
		expect(blogHtml).toContain('href="/open-dv/blog/v2-1-2-release/"');
		expect(blogHtml).toContain('href="/open-dv/blog/v2-1-1-release/"');
		expect(blogHtml).toContain('href="/open-dv/blog/v2-1-0-release/"');
		expect(blogHtml).toContain('href="/open-dv/blog/v2-0-0-release/"');

		const postHtmlEntries = BLOG_POSTS.map((post) => ({
			post,
			route: `/blog/${post.slug}/`,
			html: readDist("blog", post.slug, "index.html"),
		}));

		const homeIds = collectIdsAndCheckDuplicates(homeHtml);
		const tutIds = collectIdsAndCheckDuplicates(tutHtml);
		const blogIds = collectIdsAndCheckDuplicates(blogHtml);
		const aboutIds = collectIdsAndCheckDuplicates(aboutHtml);
		const idsByRoute: Record<string, ReadonlySet<string>> = {
			"/": homeIds,
			"/tutorials/": tutIds,
			"/blog/": blogIds,
			"/about/": aboutIds,
		};
		for (const item of postHtmlEntries) {
			idsByRoute[item.route] = collectIdsAndCheckDuplicates(item.html);
		}

		const routePairs: readonly (readonly [string, ReadonlySet<string>])[] = [
			[homeHtml, homeIds],
			[tutHtml, tutIds],
			[blogHtml, blogIds],
			[aboutHtml, aboutIds],
			[notFoundHtml, collectIdsAndCheckDuplicates(notFoundHtml)],
			...postHtmlEntries.map(
				(p) => [p.html, idsByRoute[p.route] ?? new Set<string>()] as const,
			),
		];
		for (const [html, ids] of routePairs) {
			assertRouteUrls(collectUrls(html), ids, idsByRoute);
			expect(html.includes("data-youtube-id=")).toBe(
				html.includes("frame-src https://www.youtube-nocookie.com"),
			);
		}

		const evergreenHtml = [
			homeHtml,
			tutHtml,
			blogHtml,
			aboutHtml,
			...postHtmlEntries
				.filter((p) => p.post.lifecycle === "evergreen")
				.map((p) => p.html),
		];
		for (const html of evergreenHtml) {
			for (const pat of DRIFT_PATTERNS) {
				expect(pat.test(html)).toBe(false);
			}
		}

		const guideRedirect = readDist("guide", "index.html");
		const walkRedirect = readDist("walkthrough", "index.html");
		expect(guideRedirect).toContain(
			'<meta http-equiv="refresh" content="0; url=/open-dv/blog/technical-whitepaper/"/>',
		);
		expect(walkRedirect).toContain(
			'<meta http-equiv="refresh" content="0; url=/open-dv/tutorials/"/>',
		);
	});

	test("shared Guide compiler and homepage fixtures match expectations", () => {
		expect(splitPipeRow("| `a || b` | `'-1:^^'` |")).toEqual([
			"`a || b`",
			"`'-1:^^'`",
		]);
		expect(() =>
			compileGuideMarkdown("[diagram:bad_id]", { strictDiagrams: true }),
		).toThrow();
		expect(() =>
			compileGuideMarkdown("![cdn](https://cdn.example.com/a.png)", {
				strictLocalAssets: true,
			}),
		).toThrow();
		const homeHtml = readDist("index.html");
		for (const expected of [
			"HLD_BRK_001",
			"staging.stg_sec_13f_holdings",
			"UNHEX(SHA256",
			"sat_contact_pii",
		]) {
			expect(homeHtml).toContain(expected);
		}
	});

	test("builds cleanly at root '/' without /open-dv/ prefix", async () => {
		const rootOutDir = join(APP_ROOT, ".tmp-dist-root");
		try {
			const res = await buildSite({ basePath: "/", outDir: rootOutDir });
			expect(res.basePath).toBe("");
			expect(readFileSync(join(rootOutDir, "CNAME"), "utf-8").trim()).toBe(
				"opendv.nogoo9.xyz",
			);
			expect(readFileSync(join(rootOutDir, "robots.txt"), "utf-8")).toContain(
				"https://opendv.nogoo9.xyz/sitemap.xml",
			);
			const sitemap = readFileSync(join(rootOutDir, "sitemap.xml"), "utf-8");
			expect(sitemap).toContain("<loc>https://opendv.nogoo9.xyz/</loc>");
			expect(sitemap).toContain(
				"<loc>https://opendv.nogoo9.xyz/blog/technical-whitepaper/</loc>",
			);

			const styledRoutes = [
				"index.html",
				"tutorials/index.html",
				"blog/index.html",
				"about/index.html",
				...BLOG_POSTS.map((p) => `blog/${p.slug}/index.html`),
			];
			for (const rel of styledRoutes) {
				const html = readFileSync(join(rootOutDir, rel), "utf-8");
				expect(html).not.toContain('href="/open-dv/');
				expect(html).not.toContain('src="/open-dv/');
				expect(html).toContain('href="/assets/site.css?v=');
			}
			expect(
				readFileSync(join(rootOutDir, "guide", "index.html"), "utf-8"),
			).toContain(
				'<meta http-equiv="refresh" content="0; url=/blog/technical-whitepaper/"/>',
			);
			expect(readFileSync(join(rootOutDir, "index.html"), "utf-8")).toContain(
				'<link rel="canonical" href="https://opendv.nogoo9.xyz/"/>',
			);
		} finally {
			rmSync(rootOutDir, { recursive: true, force: true });
		}
	});
});

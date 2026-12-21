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
import { BLOG_POSTS } from "../src/data/blog-data";
import { WORKBENCH_TUTORIALS } from "../src/data/walkthrough-data";
import youtubeIds from "../src/data/youtube-ids.json";

const APP_ROOT = resolve(import.meta.dir, "..");
const DIST_DIR = join(APP_ROOT, "dist");
const BASE_PATH = "/open-dv";
const SKIP_DIRS = new Set(["node_modules", "dist", ".astro"]);
const CHAR_LIMIT = 12_000;

const REQUIRED_FILES = [
	".nojekyll",
	"CNAME",
	"index.html",
	"guides/introduction/index.html",
	"guides/technical-whitepaper/index.html",
	"reference/cli/index.html",
	"architecture/overview/index.html",
	"components/modeling/index.html",
	"tutorials/index.html",
	"blog/index.html",
	"blog/rss.xml",
	"about/index.html",
	"404.html",
	"guide/index.html",
	"walkthrough/index.html",
	"sitemap-index.xml",
	"sitemap-0.xml",
	"robots.txt",
	"favicon.svg",
	"pagefind/pagefind.js",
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

function stripHtmlComments(html: string): string {
	return html.replaceAll("<!-- -->", "");
}

function collectIdsAndCheckDuplicates(html: string): Set<string> {
	const raw = [...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1] ?? "");
	const unique = new Set(raw);
	expect(raw.length).toBe(unique.size);
	return unique;
}

function runAstroBuild(opts: {
	readonly basePath: string;
	readonly outDir?: string;
}): void {
	const env = {
		...process.env,
		OPENDV_SITE_BASE_PATH: opts.basePath,
		OPENDV_SITE_ORIGIN: "https://opendv.nogoo9.xyz",
	};
	const sync = Bun.spawnSync(["bun", "scripts/sync-docs.mjs"], {
		cwd: APP_ROOT,
		env,
		stdout: "pipe",
		stderr: "pipe",
	});
	if (sync.exitCode !== 0) {
		throw new Error(`sync-docs failed: ${sync.stderr.toString()}`);
	}
	const args = ["bun", "x", "astro", "build"];
	if (opts.outDir) args.push("--outDir", opts.outDir);
	const built = Bun.spawnSync(args, {
		cwd: APP_ROOT,
		env,
		stdout: "pipe",
		stderr: "pipe",
	});
	if (built.exitCode !== 0) {
		throw new Error(
			`astro build failed:\n${built.stdout.toString()}\n${built.stderr.toString()}`,
		);
	}
}

const readDist = (...parts: string[]): string =>
	readFileSync(join(DIST_DIR, ...parts), "utf-8");

beforeAll(() => {
	runAstroBuild({ basePath: BASE_PATH });
}, 60_000);

describe("@opendv/website Astro + Starlight build & invariants", () => {
	test("emits all editorial, blog, and Starlight docs routes, fonts, and zero video binaries", () => {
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
		const astroAssets = readdirSync(join(DIST_DIR, "_astro"));
		expect(astroAssets.some((f) => f.endsWith(".css"))).toBe(true);
		expect(astroAssets.some((f) => f.endsWith(".js"))).toBe(true);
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

		expect(WORKBENCH_TUTORIALS).toHaveLength(8);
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

	test("validates sitemap-index/sitemap-0, redirects, URLs, CSP parity, and lifecycle-scoped drift", () => {
		const sitemapIndex = readDist("sitemap-index.xml");
		expect(sitemapIndex).toContain("sitemap-0.xml");
		const sitemap = readDist("sitemap-0.xml");
		expect(sitemap).toContain(
			'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
		);
		expect(sitemap).toContain("/guides/introduction/</loc>");
		expect(sitemap).toContain("/tutorials/</loc>");
		expect(sitemap).toContain("/blog/</loc>");
		expect(sitemap).toContain("/blog/technical-whitepaper/</loc>");
		expect(sitemap).toContain("/about/</loc>");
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
		expect(stripHtmlComments(tutHtml)).toContain("Showing 8 of 8 tutorials");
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

		for (const html of [homeHtml, tutHtml, blogHtml, aboutHtml, notFoundHtml]) {
			collectIdsAndCheckDuplicates(html);
			expect(html.includes("data-youtube-id=")).toBe(
				html.includes("frame-src https://www.youtube-nocookie.com"),
			);
		}
		for (const p of postHtmlEntries) {
			collectIdsAndCheckDuplicates(p.html);
			expect(p.html.includes("data-youtube-id=")).toBe(
				p.html.includes("frame-src https://www.youtube-nocookie.com"),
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
			'<meta http-equiv="refresh" content="0; url=/open-dv/blog/technical-whitepaper/">',
		);
		expect(walkRedirect).toContain(
			'<meta http-equiv="refresh" content="0; url=/open-dv/tutorials/">',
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

	test("builds cleanly at root '/' without /open-dv/ prefix", () => {
		const rootOutDir = join(APP_ROOT, ".tmp-dist-root");
		try {
			runAstroBuild({ basePath: "/", outDir: rootOutDir });
			expect(readFileSync(join(rootOutDir, "CNAME"), "utf-8").trim()).toBe(
				"opendv.nogoo9.xyz",
			);
			expect(readFileSync(join(rootOutDir, "robots.txt"), "utf-8")).toContain(
				"https://opendv.nogoo9.xyz/sitemap-index.xml",
			);
			const sitemap = readFileSync(join(rootOutDir, "sitemap-0.xml"), "utf-8");
			expect(sitemap).toContain("<loc>https://opendv.nogoo9.xyz/</loc>");
			expect(sitemap).toContain(
				"<loc>https://opendv.nogoo9.xyz/guides/introduction/</loc>",
			);
			expect(sitemap).toContain(
				"<loc>https://opendv.nogoo9.xyz/blog/technical-whitepaper/</loc>",
			);

			const styledRoutes = [
				"index.html",
				"guides/introduction/index.html",
				"tutorials/index.html",
				"blog/index.html",
				"about/index.html",
				...BLOG_POSTS.map((p) => `blog/${p.slug}/index.html`),
			];
			for (const rel of styledRoutes) {
				const html = readFileSync(join(rootOutDir, rel), "utf-8");
				expect(html).not.toContain('href="/open-dv/');
				expect(html).not.toContain('src="/open-dv/');
				expect(html).toContain("/_astro/");
			}
			expect(
				readFileSync(join(rootOutDir, "guide", "index.html"), "utf-8"),
			).toContain(
				'<meta http-equiv="refresh" content="0; url=/blog/technical-whitepaper/">',
			);
			expect(readFileSync(join(rootOutDir, "index.html"), "utf-8")).toContain(
				'<link rel="canonical" href="https://opendv.nogoo9.xyz/">',
			);
		} finally {
			rmSync(rootOutDir, { recursive: true, force: true });
		}
	}, 60_000);
});

import { beforeAll, describe, expect, test } from "bun:test";
import {
	existsSync,
	readFileSync,
	readdirSync,
	rmSync,
	statSync,
} from "node:fs";
import { join, resolve } from "node:path";
import {
	compileGuideMarkdown,
	splitPipeRow,
} from "../../../web/src/build-static";
import { type BuildSiteResult, buildSite } from "../src/build";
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
	"walkthrough/index.html",
	"guide/index.html",
	"about/index.html",
	"404.html",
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
	for (const m of html.matchAll(/\b(?:href|src|poster)="([^"]*)"/gi)) {
		if (m[1] !== undefined) urls.push(m[1]);
	}
	return urls;
}

function collectIds(html: string): Set<string> {
	return new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1] ?? ""));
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
	test("emits all 4 routes, Stage 1-4 WebPs, YouTube poster/captions, hydrate.js < 15 KB, and zero .mp4s", () => {
		expect(buildResult.basePath).toBe(BASE_PATH);
		expect(existsSync(join(DIST_DIR, "tour"))).toBe(false);

		for (const rel of REQUIRED_FILES) {
			const p = join(DIST_DIR, rel);
			expect(existsSync(p)).toBe(true);
			if (rel !== ".nojekyll") expect(statSync(p).size).toBeGreaterThan(0);
		}

		const fonts = readdirSync(join(DIST_DIR, "fonts")).filter((f) =>
			f.endsWith(".woff2"),
		);
		expect(fonts).toHaveLength(4);
		expect(statSync(join(DIST_DIR, "assets", "hydrate.js")).size).toBeLessThan(
			HYDRATE_MAX_BYTES,
		);
		expect(
			walkFiles(join(APP_ROOT, "public", "video")).filter((f) =>
				f.endsWith(".mp4"),
			),
		).toEqual([]);
		expect(
			walkFiles(join(DIST_DIR, "video")).filter((f) => f.endsWith(".mp4")),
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
		const allAppFiles = walkFiles(APP_ROOT);
		const pyFiles = allAppFiles.filter((f) => f.endsWith(".py"));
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

	test("validates sitemap.xml namespace, all route/anchor URLs, and zero drift literals", () => {
		const sitemap = readDist("sitemap.xml");
		expect(sitemap).toContain(
			'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
		);
		expect(sitemap).toContain("/walkthrough/</loc>");
		expect(sitemap).toContain("/guide/</loc>");
		expect(sitemap).toContain("/about/</loc>");
		expect(sitemap).not.toContain("/tour/");

		const homeHtml = readDist("index.html");
		const walkHtml = readDist("walkthrough", "index.html");
		expect(homeHtml).toContain("ellipse");
		expect(homeHtml).toContain("frame-src https://www.youtube-nocookie.com");
		expect(homeHtml).toContain(`data-youtube-id="${youtubeIds.intro}"`);
		expect(readDist("favicon.svg")).toContain("ellipse");
		expect(walkHtml).toContain("Showing 7 of 7 tutorials");
		expect(walkHtml).toContain("frame-src https://www.youtube-nocookie.com");
		for (const tut of WORKBENCH_TUTORIALS) {
			expect(walkHtml).toContain(`data-tutorial-card="${tut.id}"`);
			const ytId = (youtubeIds as Record<string, string>)[tut.id];
			expect(ytId).toMatch(/^[A-Za-z0-9_-]{11}$/);
			expect(walkHtml).toContain(`data-youtube-id="${ytId}"`);
		}
		const guideHtml = readDist("guide", "index.html");
		const aboutHtml = readDist("about", "index.html");
		expect(aboutHtml).toContain('data-team-card="bibi"');
		expect(aboutHtml).toContain("claude-logo.svg");
		expect(aboutHtml).toContain("gemini-logo.svg");
		expect(aboutHtml).toContain("antigravity-logo.svg");
		const notFoundHtml = readDist("404.html");

		const homeIds = collectIds(homeHtml);
		const walkIds = collectIds(walkHtml);
		const guideIds = collectIds(guideHtml);
		const aboutIds = collectIds(aboutHtml);
		const idsByRoute: Record<string, ReadonlySet<string>> = {
			"/": homeIds,
			"/walkthrough/": walkIds,
			"/guide/": guideIds,
			"/about/": aboutIds,
		};

		assertRouteUrls(collectUrls(homeHtml), homeIds, idsByRoute);
		assertRouteUrls(collectUrls(walkHtml), walkIds, idsByRoute);
		assertRouteUrls(collectUrls(guideHtml), guideIds, idsByRoute);
		assertRouteUrls(collectUrls(aboutHtml), aboutIds, idsByRoute);
		assertRouteUrls(
			collectUrls(notFoundHtml),
			collectIds(notFoundHtml),
			idsByRoute,
		);

		for (const html of [homeHtml, walkHtml, guideHtml, aboutHtml]) {
			for (const pat of DRIFT_PATTERNS) {
				expect(pat.test(html)).toBe(false);
			}
		}
		expect(guideHtml).toContain("DV-AP-007");
	});

	test("shared Guide compiler enforces strict diagrams, local assets, backticked pipes, and fixture parity", () => {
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

	test("builds cleanly at root '/' for custom domain opendv.nogoo9.xyz without /open-dv/ prefix", async () => {
		const rootOutDir = join(APP_ROOT, ".tmp-dist-root");
		try {
			const res = await buildSite({
				basePath: "/",
				outDir: rootOutDir,
			});
			expect(res.basePath).toBe("");
			expect(readFileSync(join(rootOutDir, "CNAME"), "utf-8").trim()).toBe(
				"opendv.nogoo9.xyz",
			);
			const robots = readFileSync(join(rootOutDir, "robots.txt"), "utf-8");
			expect(robots).toContain("https://opendv.nogoo9.xyz/sitemap.xml");
			const sitemap = readFileSync(join(rootOutDir, "sitemap.xml"), "utf-8");
			expect(sitemap).toContain("<loc>https://opendv.nogoo9.xyz/</loc>");
			expect(sitemap).toContain("<loc>https://opendv.nogoo9.xyz/guide/</loc>");

			for (const rel of [
				"index.html",
				"walkthrough/index.html",
				"guide/index.html",
				"about/index.html",
			]) {
				const html = readFileSync(join(rootOutDir, rel), "utf-8");
				expect(html).not.toContain('href="/open-dv/');
				expect(html).not.toContain('src="/open-dv/');
				expect(html).toContain('href="/assets/site.css?v=');
			}
			const home = readFileSync(join(rootOutDir, "index.html"), "utf-8");
			expect(home).toContain(
				'<link rel="canonical" href="https://opendv.nogoo9.xyz/"/>',
			);
		} finally {
			rmSync(rootOutDir, { recursive: true, force: true });
		}
	});
});

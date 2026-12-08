import { createHash } from "node:crypto";
import {
	cpSync,
	existsSync,
	mkdirSync,
	readFileSync,
	readdirSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { join, relative, resolve } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { DocumentShell } from "./components/Layout";
import { SITE_ROUTES } from "./data/site-data";
import { getBasePath, withBase } from "./lib/base-path";
import { loadPublishedBlogPosts } from "./lib/blog-loader";
import {
	type SitemapUrlEntry,
	buildRedirectHtml,
	buildRobotsTxt,
	buildRssXml,
	buildSitemapXml,
} from "./lib/site-artifacts";
import { AboutPage } from "./pages/AboutPage";
import { BlogIndexPage } from "./pages/BlogIndexPage";
import { BlogPostPage } from "./pages/BlogPostPage";
import { HomePage } from "./pages/HomePage";
import { TutorialsPage } from "./pages/TutorialsPage";

export interface BuildSiteOptions {
	readonly outDir?: string | undefined;
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
}

export interface BuildSiteResult {
	readonly outDir: string;
	readonly basePath: string;
	readonly files: string[];
}

const FAVICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none">
  <rect x="1" y="1" width="30" height="30" rx="8" fill="#faf9f5" stroke="#e6dfd8" stroke-width="1.5"/>
  <g transform="translate(4 4)" fill="#141413">
    <ellipse cx="4.8" cy="10.4" rx="2.05" ry="2.75" transform="rotate(-24 4.8 10.4)"/>
    <ellipse cx="9.3" cy="6.4" rx="2.15" ry="2.95" transform="rotate(-10 9.3 6.4)"/>
    <ellipse cx="14.7" cy="6.4" rx="2.15" ry="2.95" transform="rotate(10 14.7 6.4)"/>
    <ellipse cx="19.2" cy="10.4" rx="2.05" ry="2.75" transform="rotate(24 19.2 10.4)"/>
    <path d="M12 11.2c-2.65 0-4.95 1.95-5.75 4.45-.58 1.8.65 3.65 2.55 3.65 1.15 0 2.08-.45 3.2-.45s2.05.45 3.2.45c1.9 0 3.13-1.85 2.55-3.65-.8-2.5-3.1-4.45-5.75-4.45Z"/>
  </g>
</svg>
`;

const STYLE_FILES = [
	"tokens.css",
	"layout.css",
	"components.css",
	"diagrams.css",
	"blog.css",
] as const;

const FORBIDDEN_VIDEO_EXT_RE = /\.(?:mp4|mov|webm)$/i;

function collectFiles(dir: string, rootDir: string, out: string[]): void {
	for (const entry of readdirSync(dir, { withFileTypes: true })) {
		const fullPath = join(dir, entry.name);
		if (entry.isDirectory()) {
			collectFiles(fullPath, rootDir, out);
		} else if (entry.isFile()) {
			out.push(relative(rootDir, fullPath).replaceAll("\\", "/"));
		}
	}
}

function restoreUntilFound(html: string): string {
	return html
		.replace(
			/(<div\b[^>]*\brole="tabpanel"[^>]*?\s)hidden=""/g,
			'$1hidden="until-found"',
		)
		.replace(
			/(<div\b[^>]*?)\bhidden=""([^>]*\brole="tabpanel")/g,
			'$1hidden="until-found"$2',
		);
}

function buildNotFoundHtml(
	basePath: string,
	siteOrigin?: string | undefined,
): string {
	const body = createElement(
		"section",
		{ className: "band hero-band" },
		createElement(
			"div",
			{ className: "wrap" },
			createElement("p", { className: "eyebrow" }, "404 · Route Not Found"),
			createElement("h1", null, "This blueprint route does not exist."),
			createElement(
				"p",
				{ className: "lede" },
				"Return to the Open-DV overview, explore Workbench tutorials, or read the Engineering Blog.",
			),
			createElement(
				"div",
				{ className: "btn-row" },
				createElement(
					"a",
					{
						className: "btn btn-primary",
						href: withBase(SITE_ROUTES.overview, basePath),
					},
					"Return Home",
				),
				createElement(
					"a",
					{
						className: "btn btn-secondary",
						href: withBase(SITE_ROUTES.tutorials, basePath),
					},
					"Watch Workbench Tutorials",
				),
				createElement(
					"a",
					{
						className: "btn btn-secondary",
						href: withBase(SITE_ROUTES.blog, basePath),
					},
					"Read Engineering Blog",
				),
			),
		),
	);

	const markup = renderToStaticMarkup(
		createElement(
			DocumentShell,
			{
				title: "404 — Page Not Found | open-dv",
				description: "Requested page was not found on open-dv.",
				canonicalPath: "/404.html",
				activeRoute: "not-found",
				basePath,
				...(siteOrigin !== undefined ? { siteOrigin } : {}),
			},
			body,
		),
	);

	return `<!DOCTYPE html>${markup}`;
}

function shortHash(text: string): string {
	return createHash("sha256").update(text).digest("hex").slice(0, 8);
}

function stampAssets(html: string, cssVer: string, jsVer: string): string {
	return html
		.replaceAll('assets/site.css"', `assets/site.css?v=${cssVer}"`)
		.replaceAll('assets/hydrate.js"', `assets/hydrate.js?v=${jsVer}"`);
}

export async function buildSite(
	options: BuildSiteOptions = {},
): Promise<BuildSiteResult> {
	const srcDir = import.meta.dir;
	const appRoot = resolve(srcDir, "..");
	const outDir = resolve(options.outDir ?? join(appRoot, "dist"));
	const basePath = getBasePath(options.basePath);
	const siteOrigin = options.siteOrigin;

	const publicDir = join(appRoot, "public");
	const publicRelFiles: string[] = [];
	if (existsSync(publicDir)) {
		collectFiles(publicDir, publicDir, publicRelFiles);
		for (const rel of publicRelFiles) {
			if (FORBIDDEN_VIDEO_EXT_RE.test(rel)) {
				throw new Error(`Forbidden video binary in public/: ${rel}`);
			}
			if (rel.toLowerCase().endsWith(".html")) {
				throw new Error(`Unexpected HTML file in public/: ${rel}`);
			}
		}
	}
	const publicSet = new Set(publicRelFiles);

	const posts = loadPublishedBlogPosts();
	rmSync(outDir, { recursive: true, force: true });
	mkdirSync(outDir, { recursive: true });
	if (existsSync(publicDir)) {
		cpSync(publicDir, outDir, { recursive: true, force: true });
	}

	for (const sub of [
		"tutorials",
		"blog",
		"about",
		"guide",
		"walkthrough",
		"assets",
	]) {
		mkdirSync(join(outDir, sub), { recursive: true });
	}
	for (const post of posts) {
		mkdirSync(join(outDir, "blog", post.entry.slug), { recursive: true });
	}

	const cssBundle = STYLE_FILES.map((fileName) =>
		readFileSync(join(srcDir, "styles", fileName), "utf-8"),
	).join("\n\n");
	const cssVer = shortHash(cssBundle);

	let jsVer = "00000000";
	let jsCode: string | undefined;
	const hydrateEntry = join(srcDir, "client", "hydrate.ts");
	if (existsSync(hydrateEntry)) {
		const buildResult = await Bun.build({
			entrypoints: [hydrateEntry],
			target: "browser",
			format: "esm",
			minify: true,
		});
		if (!buildResult.success) {
			const messages = buildResult.logs.map((log) => String(log)).join("; ");
			throw new Error(`Failed to bundle client/hydrate.ts: ${messages}`);
		}
		const entryOutput =
			buildResult.outputs.find((output) => output.kind === "entry-point") ??
			buildResult.outputs[0];
		if (!entryOutput) {
			throw new Error("Bun.build produced no output for client/hydrate.ts");
		}
		jsCode = await entryOutput.text();
		jsVer = shortHash(jsCode);
	}

	const stamp = (html: string) => stampAssets(html, cssVer, jsVer);
	const pageProps = {
		basePath,
		...(siteOrigin !== undefined ? { siteOrigin } : {}),
	};
	const renderPage = (element: React.ReactElement): string =>
		stamp(restoreUntilFound(`<!DOCTYPE html>${renderToStaticMarkup(element)}`));

	const outputs = new Map<string, string>([
		["assets/site.css", cssBundle],
		["index.html", renderPage(createElement(HomePage, pageProps))],
		[
			"tutorials/index.html",
			renderPage(createElement(TutorialsPage, pageProps)),
		],
		[
			"blog/index.html",
			renderPage(createElement(BlogIndexPage, { posts, ...pageProps })),
		],
		["about/index.html", renderPage(createElement(AboutPage, pageProps))],
		["404.html", stamp(buildNotFoundHtml(basePath, siteOrigin))],
		[
			"blog/rss.xml",
			buildRssXml(posts, {
				basePath,
				siteOrigin,
				rssPath: SITE_ROUTES.rss,
				blogPath: SITE_ROUTES.blog,
			}),
		],
		[
			"guide/index.html",
			buildRedirectHtml({
				fromPath: "/guide/",
				toPath: SITE_ROUTES.whitepaper,
				title: "Redirecting to Open-DV V2 Technical Whitepaper",
				basePath,
				siteOrigin,
			}),
		],
		[
			"walkthrough/index.html",
			buildRedirectHtml({
				fromPath: "/walkthrough/",
				toPath: SITE_ROUTES.tutorials,
				title: "Redirecting to Open-DV Workbench Tutorials",
				basePath,
				siteOrigin,
			}),
		],
		[".nojekyll", ""],
		["favicon.svg", FAVICON_SVG],
		["robots.txt", buildRobotsTxt({ basePath, siteOrigin })],
	]);
	if (jsCode !== undefined) outputs.set("assets/hydrate.js", jsCode);

	const needsMermaid = posts.some((p) => p.ast.hasMermaid);
	if (needsMermaid) {
		const mermaidInitEntry = join(srcDir, "client", "mermaid-init.ts");
		const mRes = await Bun.build({
			entrypoints: [mermaidInitEntry],
			target: "browser",
			format: "esm",
			minify: true,
		});
		const mOut = mRes.outputs[0];
		if (!mRes.success || !mOut) {
			throw new Error("Failed to bundle client/mermaid-init.ts.");
		}
		outputs.set("assets/mermaid-init.js", await mOut.text());
	}

	for (const post of posts) {
		outputs.set(
			`blog/${post.entry.slug}/index.html`,
			renderPage(
				createElement(BlogPostPage, { post, allPosts: posts, ...pageProps }),
			),
		);
	}

	const sitemapEntries: SitemapUrlEntry[] = [
		{ path: SITE_ROUTES.overview, changefreq: "weekly", priority: "1.0" },
		{ path: SITE_ROUTES.tutorials, changefreq: "weekly", priority: "0.85" },
		{ path: SITE_ROUTES.blog, changefreq: "weekly", priority: "0.9" },
		...posts.map((post) => ({
			path: post.urlPath,
			lastmod: post.entry.publishedAt,
			changefreq: "monthly" as const,
			priority: post.entry.featured ? "0.9" : "0.8",
		})),
		{ path: SITE_ROUTES.about, changefreq: "monthly", priority: "0.75" },
	];
	outputs.set(
		"sitemap.xml",
		buildSitemapXml(sitemapEntries, { basePath, siteOrigin }),
	);

	for (const relPath of outputs.keys()) {
		if (publicSet.has(relPath)) {
			throw new Error(
				`Generated output collides with public/ file: ${relPath}`,
			);
		}
	}
	for (const [relPath, content] of outputs) {
		writeFileSync(join(outDir, relPath), content, "utf-8");
	}
	if (needsMermaid) {
		const mermaidBundle = join(
			appRoot,
			"node_modules",
			"mermaid",
			"dist",
			"mermaid.min.js",
		);
		if (!existsSync(mermaidBundle)) {
			throw new Error(`Missing mermaid bundle: ${mermaidBundle}`);
		}
		cpSync(mermaidBundle, join(outDir, "assets", "mermaid.min.js"));
	}

	const files: string[] = [];
	collectFiles(outDir, outDir, files);
	files.sort();

	return {
		outDir,
		basePath,
		files,
	};
}

if (import.meta.main) {
	const result = await buildSite();
	console.log(
		`Built ${result.files.length} files (basePath="${result.basePath || "/"}") -> ${result.outDir}`,
	);
}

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
import { getBasePath, withBase, withOrigin } from "./lib/base-path";
import { AboutPage } from "./pages/AboutPage";
import { GuidePage } from "./pages/GuidePage";
import { HomePage } from "./pages/HomePage";
import { WalkthroughPage } from "./pages/WalkthroughPage";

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

function buildRobotsTxt(siteRootUrl: string): string {
	return `User-agent: *
Allow: /

Sitemap: ${siteRootUrl}sitemap.xml
`;
}

function buildSitemapXml(siteRootUrl: string): string {
	return `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>${siteRootUrl}</loc>
    <changefreq>weekly</changefreq>
    <priority>1.0</priority>
  </url>
  <url>
    <loc>${siteRootUrl}walkthrough/</loc>
    <changefreq>weekly</changefreq>
    <priority>0.85</priority>
  </url>
  <url>
    <loc>${siteRootUrl}guide/</loc>
    <changefreq>weekly</changefreq>
    <priority>0.85</priority>
  </url>
  <url>
    <loc>${siteRootUrl}about/</loc>
    <changefreq>monthly</changefreq>
    <priority>0.75</priority>
  </url>
</urlset>
`;
}

const STYLE_FILES = [
	"tokens.css",
	"layout.css",
	"components.css",
	"diagrams.css",
] as const;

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

function buildNotFoundHtml(basePath: string): string {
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
				"Return to the Open-DV monograph or jump straight to the narrated technical walkthrough.",
			),
			createElement(
				"div",
				{ className: "btn-row" },
				createElement(
					"a",
					{ className: "btn btn-primary", href: withBase("/", basePath) },
					"Return Home",
				),
				createElement(
					"a",
					{
						className: "btn btn-secondary",
						href: withBase("/walkthrough/", basePath),
					},
					"Open Workbench Walkthrough",
				),
				createElement(
					"a",
					{
						className: "btn btn-secondary",
						href: withBase("/guide/", basePath),
					},
					"Read Whitepaper",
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
				activeRoute: "home",
				basePath,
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

	rmSync(outDir, { recursive: true, force: true });
	mkdirSync(outDir, { recursive: true });
	mkdirSync(join(outDir, "walkthrough"), { recursive: true });
	mkdirSync(join(outDir, "guide"), { recursive: true });
	mkdirSync(join(outDir, "about"), { recursive: true });
	mkdirSync(join(outDir, "assets"), { recursive: true });

	const cssBundle = STYLE_FILES.map((fileName) =>
		readFileSync(join(srcDir, "styles", fileName), "utf-8"),
	).join("\n\n");
	writeFileSync(join(outDir, "assets", "site.css"), cssBundle, "utf-8");
	const cssVer = shortHash(cssBundle);

	let jsVer = "00000000";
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
		const jsCode = await entryOutput.text();
		writeFileSync(join(outDir, "assets", "hydrate.js"), jsCode, "utf-8");
		jsVer = shortHash(jsCode);
	}

	const stamp = (html: string) => stampAssets(html, cssVer, jsVer);
	const homeHtml = stamp(
		restoreUntilFound(
			`<!DOCTYPE html>${renderToStaticMarkup(
				createElement(HomePage, { basePath }),
			)}`,
		),
	);
	const walkthroughHtml = stamp(
		restoreUntilFound(
			`<!DOCTYPE html>${renderToStaticMarkup(
				createElement(WalkthroughPage, { basePath }),
			)}`,
		),
	);
	const guideHtml = stamp(
		restoreUntilFound(
			`<!DOCTYPE html>${renderToStaticMarkup(
				createElement(GuidePage, { basePath }),
			)}`,
		),
	);
	const aboutHtml = stamp(
		restoreUntilFound(
			`<!DOCTYPE html>${renderToStaticMarkup(
				createElement(AboutPage, { basePath }),
			)}`,
		),
	);
	const notFoundHtml = stamp(buildNotFoundHtml(basePath));
	const siteRootUrl = withOrigin("/", basePath, options.siteOrigin);

	writeFileSync(join(outDir, "index.html"), homeHtml, "utf-8");
	writeFileSync(
		join(outDir, "walkthrough", "index.html"),
		walkthroughHtml,
		"utf-8",
	);
	writeFileSync(join(outDir, "guide", "index.html"), guideHtml, "utf-8");
	writeFileSync(join(outDir, "about", "index.html"), aboutHtml, "utf-8");
	writeFileSync(join(outDir, "404.html"), notFoundHtml, "utf-8");
	writeFileSync(join(outDir, ".nojekyll"), "", "utf-8");
	writeFileSync(join(outDir, "favicon.svg"), FAVICON_SVG, "utf-8");
	writeFileSync(
		join(outDir, "robots.txt"),
		buildRobotsTxt(siteRootUrl),
		"utf-8",
	);
	writeFileSync(
		join(outDir, "sitemap.xml"),
		buildSitemapXml(siteRootUrl),
		"utf-8",
	);

	const publicDir = join(appRoot, "public");
	if (existsSync(publicDir)) {
		cpSync(publicDir, outDir, { recursive: true, force: true });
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

import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
	QUICKSTART_MODES,
	SITE_ROUTES,
	WHATS_NEW_CARDS,
} from "../src/data/site-data";
import { withBase } from "../src/lib/base-path";
import { loadPublishedBlogPosts } from "../src/lib/blog-loader";
import { rewriteRepoDocHref } from "../src/lib/repo-doc-helpers";
import { resolveCliEntryCount, resolveOpenDvVersion } from "../src/lib/version";
import { HomePage } from "../src/views/HomePage";

describe("Open-DV HomePage splash architecture", () => {
	test("renders #whats-new with 3 cards using withBase links", () => {
		expect(WHATS_NEW_CARDS).toHaveLength(3);

		const prefixedHtml = renderToStaticMarkup(
			createElement(HomePage, {
				basePath: "/open-dv",
				siteOrigin: "https://nogoo9.github.io",
			}),
		);
		const rootHtml = renderToStaticMarkup(
			createElement(HomePage, {
				basePath: "/",
				siteOrigin: "https://opendv.nogoo9.xyz",
			}),
		);

		expect(prefixedHtml).toContain('id="whats-new"');
		expect(prefixedHtml).toContain("Core 4-Stage Workflow Overview");
		expect(prefixedHtml).toContain(
			`href="${withBase(SITE_ROUTES.whitepaper, "/open-dv")}"`,
		);
		expect(prefixedHtml).toContain("0% Unverified LLM SQL");
		expect(prefixedHtml).toContain("6-Pillar Score");
		expect(resolveCliEntryCount()).toBeGreaterThanOrEqual(16);
		expect(prefixedHtml).toContain(`${resolveCliEntryCount()} entries`);
		expect(prefixedHtml).not.toContain("14 entries");
		for (const badge of [
			"Identity",
			"Relationships",
			"Append-Only History",
			"Isolated Privacy",
		]) {
			expect(prefixedHtml).toContain(badge);
		}

		for (const card of WHATS_NEW_CARDS) {
			expect(prefixedHtml).toContain(card.title.replaceAll("'", "&#x27;"));
			expect(prefixedHtml).toContain(
				`href="${withBase(card.href, "/open-dv")}"`,
			);
			expect(rootHtml).toContain(`href="${withBase(card.href, "/")}"`);
		}
	});

	test("renders 4-mode QuickStartSection with workbench, cli, mcp, and skills tabs", () => {
		expect(QUICKSTART_MODES.map((m) => m.id)).toEqual([
			"workbench",
			"cli",
			"mcp",
			"skills",
		]);

		const html = renderToStaticMarkup(
			createElement(HomePage, {
				basePath: "/open-dv",
				siteOrigin: "https://nogoo9.github.io",
			}),
		);

		expect(html).toContain("Four ways to run Open-DV on your own machine");
		for (const id of ["workbench", "cli", "mcp", "skills"] as const) {
			expect(html).toContain(`id="qs-tab-${id}"`);
			expect(html).toContain(`id="qs-panel-${id}"`);
		}
		expect(html).toContain("opendv skills list");
		expect(html).toContain("opendv skills export --target claude");
		expect(html).toContain("opendv skills export --target agents");
		expect(html).toContain("Try asking your agent");
		expect(html).toContain(
			"Help me get started with open-dv — walk me through the demo project step by step.",
		);
		expect(html).toContain(
			"Model the CSVs in ./data into a Data Vault and highlight any hard-to-undo decisions.",
		);
		expect(html).toContain(
			"Audit my existing Data Vault project and show the top risks to fix first.",
		);
		expect(html).toContain(
			"uv run opendv --json constraints analyze --project am_demo",
		);
	});

	test("compiles v2.4.0 release post and living architecture Resource and links them from #whats-new", () => {
		expect(WHATS_NEW_CARDS.map((c) => c.href)).toEqual([
			"/blog/v2-4-0-release/",
			"/blog/architecture/",
			"/blog/agentic-modeling-context-and-synthesis/",
		]);

		const posts = loadPublishedBlogPosts();
		const rel = posts.find((p) => p.entry.slug === "v2-4-0-release");
		const arch = posts.find((p) => p.entry.slug === "architecture");
		expect(rel?.entry.category).toBe("Releases");
		expect(
			rel?.entry.lifecycle === "point-in-time"
				? rel.entry.openDvVersion
				: undefined,
		).toBe(resolveOpenDvVersion());
		expect(arch?.entry.category).toBe("Resources");
		expect(arch?.ast.hasMermaid).toBe(true);
	});

	test("renders interactive RiskCompare, ScoreSimulator, and collapsible DiagramShell internals", () => {
		const html = renderToStaticMarkup(
			createElement(HomePage, {
				basePath: "/open-dv",
				siteOrigin: "https://nogoo9.github.io",
			}),
		);

		expect(html).toContain('id="risk-compare"');
		for (const id of ["collision", "update", "pii"] as const) {
			expect(html).toContain(`id="risk-tab-${id}"`);
			expect(html).toContain(`id="risk-panel-${id}"`);
		}
		expect(html).toContain('id="score-simulator"');
		expect(html).toContain('id="score-tab-before"');
		expect(html).toContain('id="score-tab-after"');
		expect(html).toContain("BLOCKER_CAP = 74.0");
		expect(html).toContain("CON-LNK-004");
		expect(html).toContain('class="code-disclosure"');
	});

	test("rewriteRepoDocHref rejects dangerous URL schemes including vbscript:", () => {
		for (const bad of [
			"javascript:alert(1)",
			"vbscript:msgbox(1)",
			"data:text/html,<script>",
			"file:///etc/passwd",
		]) {
			expect(() =>
				rewriteRepoDocHref(bad, "README.md", new Map(), new Set()),
			).toThrow("Disallowed link target");
		}
	});
});

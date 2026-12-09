import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QUICKSTART_MODES, WHATS_NEW_CARDS } from "../src/data/site-data";
import { withBase } from "../src/lib/base-path";
import { HomePage } from "../src/pages/HomePage";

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
		expect(html).toContain("uv run opendv skills list");
		expect(html).toContain(
			"uv run opendv skills export --skill data-vault-2-modeling --target agents",
		);
	});
});

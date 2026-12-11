import { expect, test } from "@playwright/test";
import { trackHealth } from "./helpers";

test.describe("Open-DV multi-part series & Glossary E2E", () => {
	test("4-part Ontology series navigation, lightbox, Part 4 YouTube CSP, and Glossary page work", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });

		await page.goto("/open-dv/blog/ontology-concepts-attributes-enums/");
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);
		await expect(page.locator('script[src*="mermaid.min.js"]')).toHaveCount(0);

		const firstTrigger = page.locator(".blog-figure-trigger").first();
		await expect(firstTrigger).toBeVisible();
		await firstTrigger.click();
		const dlg = page.locator("#media-lightbox");
		await expect(dlg).toBeVisible();
		await expect(page.locator("#lightbox-title")).not.toBeEmpty();
		await page.locator("[data-lightbox-close]").click();
		await expect(dlg).toBeHidden();

		await firstTrigger.focus();
		await page.keyboard.press("Enter");
		await expect(dlg).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(dlg).toBeHidden();

		// Part 1 -> Part 2 -> Part 3 -> Part 4 -> Part 3
		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-from-structured-tables/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-from-structured-tables\/$/,
		);
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);

		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-enriching-unstructured-docs/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-enriching-unstructured-docs\/$/,
		);
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);

		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-governance-steward-handoff/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-governance-steward-handoff\/$/,
		);

		// Part 4 embeds Diagram 1 + YouTube facade
		await expect(
			page.locator('article.guide-content [data-node-id="ont-n-graph-a"]'),
		).toBeVisible();
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveAttribute("content", /youtube-nocookie\.com/);
		const ytTrigger = page
			.locator(".youtube-facade [data-youtube-trigger]")
			.first();
		await expect(ytTrigger).toBeVisible();
		health.assertClean();

		await health.allowYoutubeAfterPassiveLoad();
		await ytTrigger.click();
		const frame = page.locator("iframe[data-youtube-frame]").first();
		await expect(frame).toBeVisible();
		await expect(frame).toHaveAttribute(
			"src",
			/https:\/\/www\.youtube-nocookie\.com\/embed\/[A-Za-z0-9_-]{11}/,
		);

		// Prev -> Part 3
		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-enriching-unstructured-docs/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-enriching-unstructured-docs\/$/,
		);

		// Visit Glossary resource & deep anchor
		await page.goto(
			"/open-dv/blog/ontology-lifecycle-glossary/#8-the-36-ontologydelta-operations-and-stage-3-handoff",
		);
		await expect(
			page.locator(
				'[id="8-the-36-ontologydelta-operations-and-stage-3-handoff"]',
			),
		).toBeVisible();
		health.assertClean();
	});

	test("agentic modeling 3-part series navigation and Part 3 YouTube facade work", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });

		await page.goto("/open-dv/blog/agentic-modeling-context-and-synthesis/");
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);
		await page.locator(".blog-figure-trigger").first().click();
		await expect(page.locator("#media-lightbox")).toBeVisible();
		await page.keyboard.press("Escape");

		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/agentic-modeling-symbolic-firewall/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/agentic-modeling-symbolic-firewall\/$/,
		);
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);

		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/agentic-modeling-critics-and-evolution/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/agentic-modeling-critics-and-evolution\/$/,
		);
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveAttribute("content", /youtube-nocookie\.com/);

		const ytTrigger = page
			.locator(".youtube-facade [data-youtube-trigger]")
			.first();
		await expect(ytTrigger).toBeVisible();
		health.assertClean();

		await health.allowYoutubeAfterPassiveLoad();
		await ytTrigger.click();
		await expect(
			page.locator("iframe[data-youtube-frame]").first(),
		).toBeVisible();
		health.assertClean();
	});
});

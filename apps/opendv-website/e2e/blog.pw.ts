import { expect, test } from "@playwright/test";
import { trackHealth } from "./helpers";

const BLOG_SLUGS = [
	"technical-whitepaper",
	"agentic-modeling-context-and-synthesis",
	"agentic-modeling-symbolic-firewall",
	"agentic-modeling-critics-and-evolution",
	"dv2-agent-reference-guide",
	"data-vault-2-introduction",
	"data-vault-modeling-antipatterns",
	"ontology-structured-data",
	"ontology-unstructured-data",
	"ontology-unification",
] as const;

test.describe("Open-DV engineering blog E2E", () => {
	test("blog index displays pinned whitepaper, 3-part Ontology series, RSS link, and zero overflow", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1024, height: 768 });
		await page.goto("/open-dv/blog/");

		await expect(
			page.locator('#site-menu a[href="/open-dv/blog/"]'),
		).toHaveAttribute("aria-current", "page");
		await expect(
			page.locator('a[href="/open-dv/blog/rss.xml"]').first(),
		).toBeVisible();
		await expect(
			page.locator('a[href="/open-dv/blog/technical-whitepaper/"]').first(),
		).toBeVisible();
		await expect(
			page
				.locator('a[href="/open-dv/blog/data-vault-2-introduction/"]')
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator('a[href="/open-dv/blog/data-vault-modeling-antipatterns/"]')
				.first(),
		).toBeVisible();
		for (const slug of [
			"agentic-modeling-context-and-synthesis",
			"agentic-modeling-symbolic-firewall",
			"agentic-modeling-critics-and-evolution",
		]) {
			await expect(
				page.locator(`a[href="/open-dv/blog/${slug}/"]`).first(),
			).toBeVisible();
		}
		await expect(page.locator(".section-intro").nth(0)).toContainText(
			"online-retail dataset",
		);
		await expect(page.locator(".section-intro").nth(1)).toContainText(
			"structured table profiling",
		);
		await expect(
			page
				.locator(
					'[data-blog-section="resources"] a[href="/open-dv/blog/dv2-agent-reference-guide/"]',
				)
				.first(),
		).toBeVisible();

		for (const partNum of [1, 2, 3]) {
			await expect(page.locator("main")).toContainText(`Part ${partNum} of 3`);
		}
		await page.setViewportSize({ width: 390, height: 844 });
		const idxOverflow = await page.evaluate(
			() => document.documentElement.scrollWidth <= window.innerWidth,
		);
		expect(idxOverflow).toBe(true);

		for (const slug of BLOG_SLUGS) {
			for (const [width, height] of [
				[1024, 768],
				[390, 844],
			] as const) {
				await page.setViewportSize({ width, height });
				await page.goto(`/open-dv/blog/${slug}/`);
				await expect(page.locator("h1")).toBeVisible();
				const noOverflow = await page.evaluate(
					() => document.documentElement.scrollWidth <= window.innerWidth,
				);
				expect(noOverflow).toBe(true);
			}
		}

		health.assertClean();
	});

	test("dv2-agent-reference-guide renders all 7 official client-side Mermaid SVG diagrams cleanly", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });
		await page.goto("/open-dv/blog/dv2-agent-reference-guide/");

		const mermaidSvgs = page.locator(".blog-mermaid-wrap .mermaid svg");
		await expect(mermaidSvgs).toHaveCount(7, { timeout: 15000 });
		await expect(mermaidSvgs.nth(0)).toContainText("vw_<esat>_intervals");
		await expect(mermaidSvgs.nth(2)).toContainText("hub_<entity>");
		await expect(mermaidSvgs.nth(3)).toContainText("<len>:<val>");
		for (let i = 0; i < 7; i++) {
			const box = await mermaidSvgs.nth(i).boundingBox();
			expect(box?.width ?? 0).toBeGreaterThan(20);
			expect(box?.height ?? 0).toBeGreaterThan(20);
		}

		const firstFig = page.locator("[data-mermaid-figure]").first();
		const resetBtn = firstFig.locator('[data-mermaid-zoom="reset"]');
		const zoomInBtn = firstFig.locator('[data-mermaid-zoom="in"]');
		const expandBtn = firstFig.locator("[data-mermaid-expand]");
		const baseWidth = (await mermaidSvgs.first().boundingBox())?.width ?? 0;
		await zoomInBtn.click();
		await expect(resetBtn).toHaveText("125%");
		const zoomedWidth = (await mermaidSvgs.first().boundingBox())?.width ?? 0;
		expect(zoomedWidth).toBeGreaterThan(baseWidth);
		await resetBtn.click();
		await expect(resetBtn).toHaveText("100%");

		await expandBtn.click();
		const dlg = page.locator("dialog.blog-mermaid-dialog[open]");
		await expect(dlg).toBeVisible();
		await expect(dlg.locator("svg")).toBeVisible();
		await dlg.locator('[data-mermaid-zoom="in"]').click();
		await expect(dlg.locator('[data-mermaid-zoom="reset"]')).toHaveText("125%");
		await page.keyboard.press("Escape");
		await expect(dlg).toBeHidden();
		await expect(page.locator("[data-mermaid-figure]")).toHaveCount(7);
		health.assertClean();
	});

	test("series Prev/Next navigation, figure lightbox keyboard controls, and YouTube CSP scoping work", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });

		// Part 1: no youtube-nocookie CSP or mermaid script + lightbox click & Enter/Escape keyboard support
		await page.goto("/open-dv/blog/ontology-structured-data/");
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

		// Keyboard open (Enter & Space) & Escape close
		await firstTrigger.focus();
		await page.keyboard.press("Enter");
		await expect(dlg).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(dlg).toBeHidden();

		await firstTrigger.focus();
		await page.keyboard.press("Space");
		await expect(dlg).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(dlg).toBeHidden();

		// Series Prev/Next navigation: Part 1 -> Part 2 -> Part 3 -> Part 2
		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-unstructured-data/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-unstructured-data\/$/,
		);
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);

		await page
			.locator('.blog-series-nav a[href="/open-dv/blog/ontology-unification/"]')
			.click();
		await expect(page).toHaveURL(/\/open-dv\/blog\/ontology-unification\/$/);

		// Part 3: passive YouTube facade uses local poster with 0 external requests, click mounts iframe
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

		// Navigate back to Part 2 via Prev link
		await page
			.locator(
				'.blog-series-nav a[href="/open-dv/blog/ontology-unstructured-data/"]',
			)
			.click();
		await expect(page).toHaveURL(
			/\/open-dv\/blog\/ontology-unstructured-data\/$/,
		);
		health.assertClean();
	});

	test("legacy /guide/ and /walkthrough/ static redirects land cleanly", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.goto("/open-dv/guide/");
		await page.waitForURL(/\/open-dv\/blog\/technical-whitepaper\/$/);
		await expect(page.locator("h1")).toContainText("Whitepaper");

		await page.goto("/open-dv/walkthrough/");
		await page.waitForURL(/\/open-dv\/tutorials\/$/);
		await expect(page.locator("[data-tutorial-card]")).toHaveCount(7);
		health.assertClean();
	});

	test("agentic modeling 3-part series navigation, SVGs, and Part 3 YouTube facade work", async ({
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

import { expect, test } from "@playwright/test";
import { trackHealth } from "./helpers";

const BLOG_SLUGS = [
	"technical-whitepaper",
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

		for (const partNum of [1, 2, 3]) {
			await expect(page.locator("main")).toContainText(`Part ${partNum} of 3`);
		}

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

	test("series Prev/Next navigation, figure lightbox keyboard controls, and YouTube CSP scoping work", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });

		// Part 1: no youtube-nocookie CSP + lightbox click & Enter/Escape keyboard support
		await page.goto("/open-dv/blog/ontology-structured-data/");
		await expect(
			page.locator('meta[http-equiv="Content-Security-Policy"]'),
		).toHaveCount(0);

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
});

import { expect, test } from "@playwright/test";
import { trackHealth } from "./helpers";

test.describe("Open-DV website E2E", () => {
	test("routes render light theme cleanly across desktop, 900px tablet, and 390px mobile with >=44px controls", async ({
		page,
	}) => {
		const health = trackHealth(page);
		for (const route of [
			"/open-dv/",
			"/open-dv/tutorials/",
			"/open-dv/blog/",
			"/open-dv/blog/technical-whitepaper/",
			"/open-dv/about/",
		]) {
			for (const [width, height] of [
				[1440, 900],
				[900, 900],
				[390, 844],
			] as const) {
				await page.setViewportSize({ width, height });
				await page.goto(route);
				await expect(page.locator('meta[name="color-scheme"]')).toHaveAttribute(
					"content",
					"light",
				);
				const fit = await page.evaluate(() => ({
					bg: getComputedStyle(document.body).backgroundColor,
					noOverflow: document.documentElement.scrollWidth <= window.innerWidth,
				}));
				expect(fit).toEqual({ bg: "rgb(250, 249, 245)", noOverflow: true });
			}
		}

		await page.setViewportSize({ width: 390, height: 844 });
		await page.goto("/open-dv/");
		await page.locator("#qs-tab-skills").click();
		await expect(page.locator("#qs-panel-skills")).toBeVisible();
		const skillsMobileFit = await page.evaluate(
			() => document.documentElement.scrollWidth <= window.innerWidth,
		);
		expect(skillsMobileFit).toBe(true);
		await expect(
			page.locator("#qs-panel-skills .copy-btn[data-copy-text]"),
		).toHaveCount(6);
		await expect(
			page.locator("#qs-panel-skills .copy-btn[data-copy-text]").last(),
		).toHaveAttribute(
			"data-copy-text",
			"Audit my existing Data Vault project and show the top risks to fix first.",
		);
		const promptBoxesFit = await page.evaluate(() => {
			const boxes = [
				...document.querySelectorAll<HTMLElement>(
					'#qs-panel-skills .cmd-box[data-starter-prompt="true"]',
				),
			];
			return (
				boxes.length === 3 &&
				boxes.every((el) => el.scrollWidth <= el.clientWidth)
			);
		});
		expect(promptBoxesFit).toBe(true);

		await page.setViewportSize({ width: 900, height: 900 });
		await page.goto("/open-dv/");
		await expect(
			page.locator('#site-menu a[href="/open-dv/"]'),
		).toHaveAttribute("aria-current", "page");
		const tabletNav = await page.evaluate(() => {
			const links = [...document.querySelectorAll(".site-menu a")];
			const ys = links.map((a) => Math.round(a.getBoundingClientRect().top));
			const menuBtn = document.querySelector(
				".menu-button",
			) as HTMLElement | null;
			return {
				count: links.length,
				singleRow: new Set(ys).size === 1,
				menuHidden: menuBtn
					? getComputedStyle(menuBtn).display === "none"
					: false,
			};
		});
		expect(tabletNav).toEqual({ count: 5, singleRow: true, menuHidden: true });

		await page.setViewportSize({ width: 390, height: 844 });
		const menuBox = await page.locator(".menu-button").boundingBox();
		expect(menuBox?.height ?? 0).toBeGreaterThanOrEqual(44);
		expect(menuBox?.width ?? 0).toBeGreaterThanOrEqual(44);
		await page.locator(".menu-button").click();
		await expect(page.locator("#site-menu")).toBeVisible();
		await page.locator('#site-menu a[href="/open-dv/blog/"]').click();
		await expect(page).toHaveURL(/\/open-dv\/blog\/$/);
		await page
			.locator('a[href="/open-dv/blog/technical-whitepaper/"]')
			.first()
			.click();
		await expect(page).toHaveURL(/\/open-dv\/blog\/technical-whitepaper\/$/);
		await expect(page.locator("details.guide-toc-mobile")).toBeVisible();
		health.assertClean();
	});

	test("3x3 interactive diagrams, fault overlays, SVG lightbox markers, tabs, and intro YouTube facade work", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/open-dv/");

		for (const rootId of ["ontology", "vault", "day2"]) {
			const root = page.locator(`[data-stepper-root="${rootId}"]`);
			const viewTabs = root.locator("[data-view-btn]");
			expect(await viewTabs.count()).toBe(3);
			for (let i = 0; i < 3; i++) {
				const tab = viewTabs.nth(i);
				const vId = await tab.getAttribute("data-view-btn");
				await tab.click();
				await expect(tab).toHaveAttribute("aria-selected", "true");
				await expect(root.locator(`[data-view-panel="${vId}"]`)).toBeVisible();
			}
			await viewTabs.first().click();
		}

		// Vault bug overlays
		const vault = page.locator('[data-stepper-root="vault"]');
		await vault.locator('[data-fault-toggle="v6b-pii-mixed"]').click();
		await expect(
			vault.locator('[data-fault-overlay="v6b-pii-mixed"]'),
		).toHaveAttribute("data-visible", "true");
		await expect(
			vault.locator('[data-fault-panel="v6b-pii-mixed"]'),
		).toBeVisible();

		// Formal spec & collapsible technical internals link cleanly
		const disc = vault.locator("details.spec-disclosure").first();
		await disc.locator("summary").click();
		await expect(
			disc.locator('a[href*="/open-dv/blog/technical-whitepaper/#"]'),
		).toBeVisible();
		const codeDisc = vault.locator("details.code-disclosure").first();
		await codeDisc.locator("summary").click();
		await expect(codeDisc.locator("pre")).toBeVisible();

		// Interactive Risk Comparison & 6-Pillar Score Simulator tabs
		await page.locator("#risk-tab-pii").click();
		await expect(page.locator("#risk-panel-pii")).toBeVisible();
		await page.locator("#score-tab-after").click();
		await expect(page.locator("#score-panel-after")).toBeVisible();

		// SVG Lightbox preserves prefixed marker IDs
		await vault.locator('[data-lightbox-open="vault"]').click();
		const dlg = page.locator("#media-lightbox");
		await expect(dlg).toBeVisible();
		const markerCheck = await dlg.evaluate((d) => ({
			hasMarker: Boolean(d.querySelector("marker#lb-vlt-arrow")),
			hasRef: Boolean(d.querySelector('line[marker-end="url(#lb-vlt-arrow)"]')),
		}));
		expect(markerCheck).toEqual({ hasMarker: true, hasRef: true });
		await page.locator("[data-lightbox-close]").click();

		// Dialect tabs & Quick Start tabs
		await page.locator("#tab-snowflake").click();
		await expect(page.locator("#panel-snowflake")).toBeVisible();
		await page.locator("#qs-tab-cli").click();
		await expect(page.locator("#qs-panel-cli")).toBeVisible();

		// Passive load uses local WebP facade (0 external requests); seek click mounts YouTube iframe
		await expect(
			page.locator(
				'[data-video-scope="intro"] .youtube-facade [data-youtube-trigger]',
			),
		).toHaveCount(1);
		health.assertClean();
		await health.allowYoutubeAfterPassiveLoad();
		await page
			.locator('[data-video-target="intro-video"][data-video-seek]')
			.nth(1)
			.click();
		const introIframe = page.locator(
			'[data-video-scope="intro"] iframe[data-youtube-frame]',
		);
		await expect(introIframe).toBeVisible();
		await expect(introIframe).toHaveAttribute(
			"src",
			/https:\/\/www\.youtube-nocookie\.com\/embed\/[A-Za-z0-9_-]{11}\?.*start=\d+/,
		);
		health.assertClean();
	});

	test("tutorials YouTube facades, filtering, whitepaper anchor parity, and prefers-reduced-motion", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.emulateMedia({ reducedMotion: "reduce" });
		await page.goto("/open-dv/");
		await expect(
			page.locator('[data-step-play="true"]').first(),
		).toBeDisabled();

		await page.goto("/open-dv/tutorials/");
		await expect(page.locator("[data-tutorial-card]")).toHaveCount(8);
		await expect(
			page.locator(
				"[data-tutorial-card] .youtube-facade [data-youtube-trigger]",
			),
		).toHaveCount(8);
		await expect(page.locator("[data-tutorial-card] video")).toHaveCount(0);
		await page
			.locator('[data-transcript-filter="true"]')
			.fill("Clarification Hold");
		await expect(page.locator('[data-transcript-count="true"]')).toContainText(
			"Showing 1 of 8 tutorials",
		);
		await page.locator('[data-transcript-filter="true"]').fill("steward hold");
		await expect(page.locator('[data-transcript-count="true"]')).toContainText(
			"Showing 1 of 8 tutorials",
		);
		await page.locator('[data-transcript-filter="true"]').fill("");
		await expect(page.locator('[data-transcript-count="true"]')).toContainText(
			"Showing 8 of 8 tutorials",
		);
		health.assertClean();
		await health.allowYoutubeAfterPassiveLoad();
		await page
			.locator('[data-video-target="tut-01-setup-profiling-video"]')
			.nth(1)
			.click();
		const tutIframe = page.locator(
			'[data-tutorial-card="tut-01-setup-profiling"] iframe[data-youtube-frame]',
		);
		await expect(tutIframe).toBeVisible();
		await expect(tutIframe).toHaveAttribute(
			"src",
			/https:\/\/www\.youtube-nocookie\.com\/embed\/[A-Za-z0-9_-]{11}\?.*start=\d+/,
		);

		await page.goto(
			"/open-dv/blog/technical-whitepaper/#3-3-loop-cegar-synthesis-verification-stack",
		);
		await expect(
			page.locator('[id="3-3-loop-cegar-synthesis-verification-stack"]'),
		).toBeVisible();
		await expect(page.locator("article.guide-content svg")).toHaveCount(8);
		await expect(page.locator("article.guide-content")).toContainText(
			"sources/",
		);
		await expect(page.locator("article.guide-content")).toContainText(
			"L1 + V1-V5 & V6b",
		);

		await page.goto("/open-dv/about/");
		await expect(page.locator("[data-team-card]")).toHaveCount(18);
		const imgStats = await page.evaluate(() => {
			const imgs = [...document.querySelectorAll("[data-team-card] img")];
			return imgs.map((img) => {
				const el = img as HTMLImageElement;
				return el.complete && el.naturalWidth > 0;
			});
		});
		expect(imgStats).toHaveLength(18);
		expect(imgStats.every(Boolean)).toBe(true);
		health.assertClean();
	});

	test("light/dark theme toggle persists into Starlight docs and Pagefind assets load", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/open-dv/");
		await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
		await page.locator("[data-theme-toggle]").click();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
		await expect
			.poll(() =>
				page.evaluate(() => getComputedStyle(document.body).backgroundColor),
			)
			.toBe("rgb(20, 19, 17)");
		await page
			.locator('#site-menu a[href="/open-dv/guides/introduction/"]')
			.click();
		await expect(page).toHaveURL(/\/open-dv\/guides\/introduction\/$/);
		await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
		await expect(page.locator(".sl-markdown-content")).toContainText("Open-DV");
		await page.goto("/open-dv/");
		await page.locator("[data-theme-toggle]").click();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
		health.assertClean();
	});
});

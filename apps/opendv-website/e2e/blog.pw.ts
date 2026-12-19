import { expect, test } from "@playwright/test";
import { trackHealth } from "./helpers";

const BLOG_SLUGS = [
	"technical-whitepaper",
	"agentic-modeling-context-and-synthesis",
	"agentic-modeling-symbolic-firewall",
	"agentic-modeling-critics-and-evolution",
	"dv2-agent-reference-guide",
	"enterprise-100k-table-scaling-and-federation",
	"end-to-end-reasoning-across-stages",
	"vault-lock-in-constraints-and-scoring",
	"data-vault-2-introduction",
	"data-vault-modeling-antipatterns",
	"ontology-concepts-attributes-enums",
	"ontology-from-structured-tables",
	"ontology-enriching-unstructured-docs",
	"ontology-governance-steward-handoff",
	"ontology-lifecycle-glossary",
	"v2-4-0-release",
	"v2-3-0-release",
	"v2-2-0-release",
	"v2-1-2-release",
	"v2-1-1-release",
	"v2-1-0-release",
	"v2-0-0-release",
] as const;

test.describe("Open-DV engineering blog E2E", () => {
	test("blog index displays pinned whitepaper, series intros, glossary resource, and zero overflow", async ({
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
				.locator(
					'a[href="/open-dv/blog/vault-lock-in-constraints-and-scoring/"]',
				)
				.first(),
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

		const ontSection = page.locator("section").filter({
			has: page.getByRole("heading", {
				name: "Ontology Construction Deep Dive",
			}),
		});
		await expect(ontSection.locator(".section-intro")).toContainText(
			"Asset Management (FIBO), Healthcare EHR",
		);
		for (const partNum of [1, 2, 3, 4]) {
			await expect(ontSection).toContainText(`Part ${partNum} of 4`);
		}

		const modSection = page.locator("section").filter({
			has: page.getByRole("heading", {
				name: "Agentic Data Vault 2.0 Modeling Deep Dive",
			}),
		});
		await expect(modSection.locator(".section-intro")).toContainText(
			"Data Vault 2.0 modeling",
		);
		for (const partNum of [1, 2, 3]) {
			await expect(modSection).toContainText(`Part ${partNum} of 3`);
		}

		await expect(
			page
				.locator(
					'[data-blog-section="resources"] a[href="/open-dv/blog/dv2-agent-reference-guide/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="resources"] a[href="/open-dv/blog/ontology-lifecycle-glossary/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-4-0-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-3-0-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-2-0-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-1-2-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-1-1-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-1-0-release/"]',
				)
				.first(),
		).toBeVisible();
		await expect(
			page
				.locator(
					'[data-blog-section="releases"] a[href="/open-dv/blog/v2-0-0-release/"]',
				)
				.first(),
		).toBeVisible();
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

	test("end-to-end-reasoning-across-stages explorer switches all 6 tabs cleanly", async ({
		page,
	}) => {
		const health = trackHealth(page);
		await page.setViewportSize({ width: 1280, height: 900 });
		await page.goto("/open-dv/blog/end-to-end-reasoning-across-stages/");

		const explorer = page.locator("#stage-reasoning-explorer");
		await expect(explorer).toBeVisible();
		await expect(explorer.locator('[role="tab"]')).toHaveCount(6);
		await expect(
			explorer.locator('#stage-tab-profile[aria-selected="true"]'),
		).toBeVisible();

		await explorer.locator("#stage-tab-synthesis").click();
		await expect(explorer.locator("#stage-tab-synthesis")).toHaveAttribute(
			"aria-selected",
			"true",
		);
		await expect(explorer.locator("#stage-panel-synthesis")).toBeVisible();
		await expect(explorer.locator("#stage-panel-synthesis")).toContainText(
			"esat_sal_customer",
		);

		await explorer.locator("#stage-tab-advisory").click();
		await expect(explorer.locator("#stage-panel-advisory")).toBeVisible();
		await expect(explorer.locator("#stage-panel-advisory")).toContainText(
			"CON-LNK-003",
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
		await expect(page.locator("[data-tutorial-card]")).toHaveCount(8);
		health.assertClean();
	});
});

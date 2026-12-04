import { mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { type Page, type TestInfo, expect, test } from "@playwright/test";

const publicAmDir = resolve(
	dirname(fileURLToPath(import.meta.url)),
	"../../data/public_am",
);

const EXPECTED_FONTS = [
	"dm-sans-latin.woff2",
	"instrument-serif-latin.woff2",
	"jetbrains-mono-latin.woff2",
];

type AllowedFailure = {
	urlPattern: RegExp;
	statuses: number[];
};

interface TelemetryGuard {
	requests: { url: string; method: string }[];
	fontStatuses: Record<string, number>;
	consoleErrors: string[];
	pageErrors: string[];
	unexpectedResponses: { url: string; status: number }[];
	allowFailure<T>(
		urlPattern: RegExp,
		statuses: number[],
		fn: () => Promise<T>,
	): Promise<T>;
	assertClean(requireAllFonts?: boolean): void;
}

function attachGuards(page: Page): TelemetryGuard {
	const requests: { url: string; method: string }[] = [];
	const fontStatuses: Record<string, number> = {};
	const consoleErrors: string[] = [];
	const pageErrors: string[] = [];
	const unexpectedResponses: { url: string; status: number }[] = [];
	const activeAllowlist: AllowedFailure[] = [];

	page.on("console", (msg) => {
		if (msg.type() === "error") {
			const text = msg.text();
			const expectedResourceErr =
				text.startsWith("Failed to load resource:") &&
				activeAllowlist.some((rule) =>
					rule.statuses.some((s) => text.includes(String(s))),
				);
			if (!expectedResourceErr) consoleErrors.push(text);
		}
	});
	page.on("pageerror", (err) => {
		pageErrors.push(err.message);
	});
	page.on("request", (req) => {
		const url = req.url();
		requests.push({ url, method: req.method() });
		const okScheme =
			url.startsWith("http://127.0.0.1:8420/") ||
			url.startsWith("data:") ||
			url.startsWith("blob:");
		if (!okScheme) {
			unexpectedResponses.push({ url: `EXTERNAL_REQUEST:${url}`, status: 0 });
		}
	});
	page.on("response", (res) => {
		const url = res.url();
		const status = res.status();
		if (url.includes("/assets/fonts/") && url.endsWith(".woff2")) {
			const name = url.split("/").pop() ?? url;
			fontStatuses[name] = status;
		}
		if (status >= 400) {
			const allowed = activeAllowlist.some(
				(rule) => rule.urlPattern.test(url) && rule.statuses.includes(status),
			);
			if (!allowed) unexpectedResponses.push({ url, status });
		}
	});

	return {
		requests,
		fontStatuses,
		consoleErrors,
		pageErrors,
		unexpectedResponses,
		async allowFailure<T>(
			urlPattern: RegExp,
			statuses: number[],
			fn: () => Promise<T>,
		): Promise<T> {
			const rule: AllowedFailure = { urlPattern, statuses };
			activeAllowlist.push(rule);
			try {
				return await fn();
			} finally {
				const idx = activeAllowlist.indexOf(rule);
				if (idx >= 0) activeAllowlist.splice(idx, 1);
			}
		},
		assertClean(requireAllFonts = true) {
			expect(unexpectedResponses, "zero unexpected HTTP >= 400").toEqual([]);
			expect(consoleErrors, "zero console.error").toEqual([]);
			expect(pageErrors, "zero uncaught pageerror").toEqual([]);
			if (requireAllFonts) {
				for (const f of EXPECTED_FONTS) {
					expect(fontStatuses[f], `bundled font ${f} loaded 200`).toBe(200);
				}
			}
		},
	};
}

async function assertLayoutAndA11y(page: Page) {
	const metrics = await page.evaluate(() => ({
		scrollWidth: document.documentElement.scrollWidth,
		innerWidth: window.innerWidth,
		hasHeader: Boolean(document.querySelector("header")),
		hasMain: Boolean(document.querySelector("main")),
		hasNav: Boolean(document.querySelector("nav")),
		liveInDialog: document.querySelectorAll("dialog [aria-live], dialog output")
			.length,
	}));
	expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.innerWidth);
	expect(metrics.hasHeader).toBe(true);
	expect(metrics.hasMain).toBe(true);
	expect(metrics.hasNav).toBe(true);
	expect(metrics.liveInDialog).toBe(0);
}

async function shot(page: Page, testInfo: TestInfo, filename: string) {
	const dir = process.env.OPENDV_SCREENSHOT_DIR;
	if (dir) {
		mkdirSync(dir, { recursive: true });
		await page.screenshot({ path: join(dir, filename), fullPage: false });
		return;
	}
	await page.screenshot({
		path: testInfo.outputPath(filename),
		fullPage: false,
	});
}

async function attachPathSource(page: Page, kind: string, relPath: string) {
	await page.getByRole("button", { name: "Path / Databricks" }).click();
	await page.getByLabel("Source kind").selectOption(kind);
	await page.getByLabel("Workspace path or URI").fill(relPath);
	await page.getByRole("button", { name: "Attach", exact: true }).click();
	const baseName = relPath.split("/").pop() ?? relPath;
	await expect(
		page.locator("main .pill").getByText(baseName).first(),
	).toBeVisible({
		timeout: 15_000,
	});
}

test.describe("Open-DV V2 Redesigned Workbench 3-Viewport E2E", () => {
	test("1440x920 lifecycle: Landing, Hub, Stages 1-4, Strategy, Sample-Row Proof, /guide, Legacy Redirects, Runs & Settings", async ({
		page,
	}, testInfo) => {
		test.setTimeout(180_000);
		await page.setViewportSize({ width: 1440, height: 920 });
		const guard = attachGuards(page);

		// 1. Landing & Validation + Native <dialog> Create / Delete
		await page.goto("/");
		await expect(
			page.getByRole("heading", { name: /Open-DV Data Vault Workbench/i }),
		).toBeVisible();
		await expect(
			page.getByRole("banner").getByText("Genesis v0.0.0"),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		await page.getByRole("button", { name: "+ New Project" }).click();
		const createDlg = page.locator("dialog[open]");
		await expect(createDlg).toBeVisible();
		await createDlg.getByLabel("Project ID").fill("INVALID ID!");
		await createDlg.getByRole("button", { name: "Create Project" }).click();
		await expect(
			page.getByRole("alert").getByText(/lowercase|a-z|invalid/i),
		).toBeVisible();

		await createDlg.getByLabel("Project ID").fill("am-disp");
		await createDlg.getByLabel("Domain Namespace").fill("asset_management");
		await createDlg.getByRole("button", { name: "Create Project" }).click();
		// Brand-new project navigates straight to Stage 1 Setup & Data
		await expect(
			page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }),
		).toBeVisible({ timeout: 15_000 });

		// Return to Landing to delete disposable project and create main project
		await page.goto("/");
		await page.getByLabel("Search projects").fill("am-disp");
		await expect(page.locator("main").getByText("am-disp")).toBeVisible();
		await page.getByRole("button", { name: "Delete", exact: true }).click();
		await page
			.locator("dialog[open]")
			.getByRole("button", { name: "Confirm Delete" })
			.click();
		await expect(page.locator("dialog[open]")).not.toBeVisible();
		await expect(page.locator("main article").getByText("am-disp")).toHaveCount(
			0,
		);

		await page.getByRole("button", { name: "+ New Project" }).click();
		const dlg2 = page.locator("dialog[open]");
		await dlg2.getByLabel("Project ID").fill("am-ibor-w1");
		await dlg2.getByLabel("Domain Namespace").fill("asset_management");
		await dlg2.getByLabel("Domain Mode").selectOption("fibo");
		await dlg2.getByRole("button", { name: "Create Project" }).click();
		await expect(
			page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }),
		).toBeVisible({ timeout: 15_000 });
		await shot(page, testInfo, "01_stage1_setup.png");

		// 2. Stage 1: Zero eager /ontology or /vault/ir probes, attach 3 sources, paginated catalog + hints
		const stage1Probes = guard.requests.filter((r) =>
			/\/(ontology|vault\/ir)(\?|$)/.test(r.url),
		);
		expect(
			stage1Probes,
			"no eager full-ontology or vault-ir on Stage 1",
		).toEqual([]);

		await attachPathSource(
			page,
			"sqlite",
			"public_am/am_sec_treasury_ibor.sqlite",
		);
		await attachPathSource(
			page,
			"parquet",
			"public_am/am_esg_stewardship_proxy.parquet",
		);
		await page.getByRole("button", { name: "Upload File" }).click();
		await page
			.getByLabel("Upload source file")
			.setInputFiles(join(publicAmDir, "am_stewardship_domain_notes.md"));
		await page.getByRole("button", { name: "Upload & Profile" }).click();
		await expect(
			page
				.locator("main .pill")
				.getByText(/am_stewardship_domain_notes\.md/)
				.first(),
		).toBeVisible({ timeout: 15_000 });

		await page
			.locator("#hints-box")
			.fill("Use natural SEC CIK and issuer keys.");
		await page.getByRole("button", { name: "Save Hints" }).click();
		await expect(
			page.getByRole("button", { name: "holdings_13f" }),
		).toBeVisible();
		await page.getByRole("button", { name: "holdings_13f" }).click();
		await expect(page.locator("main").getByText(/rows\)/i)).toBeVisible();

		// 3. Stage 2: Discovery, Hold answer, OntologyExplorerTab, ExtractedEvidenceTab, AskFIBO & Guide dirty preservation
		await page
			.getByRole("button", { name: "Continue to Business Concepts →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }),
		).toBeVisible();

		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/ontology/construct") &&
					res.request().method() === "POST",
			),
			page.getByRole("button", { name: "Discover Business Concepts" }).click(),
		]);

		// Wait for Hold checkpoint or completion, then answer Clarification Hold if prompted
		await expect(
			page.getByText(/STEP4 · (HOLD_CHECKPOINTED|COMPLETED)/i),
		).toBeVisible({ timeout: 20_000 });
		if (await page.getByText(/STEP4 · HOLD_CHECKPOINTED/i).isVisible()) {
			await page.getByRole("tab", { name: "Draft Glossary & Holds" }).click();
			const submitAns = page.getByRole("button", { name: /Submit Answer/i });
			await expect(submitAns).toBeVisible({ timeout: 10_000 });
			await submitAns.click();
		}
		await expect(page.getByText(/STEP4 · COMPLETED/i)).toBeVisible({
			timeout: 25_000,
		});

		// Stage staged grounded candidates via Extracted Evidence and commit to Graph A
		await page.getByRole("tab", { name: "Extracted Evidence" }).click();
		await expect(page.getByText(/Staged Extraction Inbox/i)).toBeVisible();
		await page.getByRole("button", { name: "Accept All Grounded" }).click();
		await expect(page.getByText(/unsaved edit\(s\)/i)).toBeVisible({
			timeout: 10_000,
		});
		await page.getByRole("button", { name: "Validate & Save" }).click();
		await expect(page.getByText(/unsaved edit\(s\)/i)).not.toBeVisible({
			timeout: 15_000,
		});

		await page.getByRole("tab", { name: "Ontology Explorer" }).click();
		await expect(
			page
				.locator("main")
				.getByText(/InstitutionalFiler|Institutional Filer|Portfolio/i)
				.first(),
		).toBeVisible({ timeout: 25_000 });
		await shot(page, testInfo, "02_stage2_concepts.png");

		// Test Ask FIBO drawer
		await page.getByRole("button", { name: "Ask FIBO" }).click();
		const fiboDlg = page.locator("dialog[open]");
		await expect(fiboDlg).toBeVisible();
		await fiboDlg.getByLabel("FIBO search query").fill("Financial Security");
		await fiboDlg
			.getByRole("button", { name: "Search FIBO", exact: true })
			.click();
		await expect(
			fiboDlg.getByRole("button", { name: "Copy IRI" }).first(),
		).toBeVisible({
			timeout: 10_000,
		});
		await fiboDlg.getByRole("button", { name: "Close" }).click();

		// Queue an edit op -> verify unsaved state survives SPA navigation to /guide and back via Workspace
		await page.getByRole("tab", { name: "Edit", exact: true }).click();
		await page
			.getByLabel("Concept Description")
			.fill("Refined institutional filer definition for Wave 1.");
		await page.getByRole("button", { name: "Queue Description Edit" }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).toBeVisible();

		await page.getByRole("link", { name: "Guide", exact: true }).click();
		await expect(page).toHaveURL(/\/guide\?tab=intro/);
		await expect(
			page.getByRole("heading", { name: /Open-DV/i }).first(),
		).toBeVisible();
		await page.getByRole("tab", { name: "Technical Whitepaper" }).click();
		await expect(page).toHaveURL(/\/guide\?tab=whitepaper/);
		await shot(page, testInfo, "03_guide_whitepaper.png");

		await page.getByRole("link", { name: "Workspace", exact: true }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).toBeVisible();
		await page.getByRole("button", { name: "Validate & Save" }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).not.toBeVisible({
			timeout: 15_000,
		});

		// Verify /guide?tab=whitepaper offline cold reload renders diagrams
		await page.goto("/guide?tab=whitepaper");
		await page.reload();
		await expect(page.locator("main svg").first()).toBeVisible();
		await page.goto("/projects/am-ibor-w1/concepts?tab=explorer");
		await expect(
			page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }),
		).toBeVisible();

		// 4. Stage 3: ModelingStrategyDialog, Build Vault, Zone Explorer, Scorecard, Fragility & Sample-Row Proof
		await page
			.getByRole("button", { name: "Continue to Vault Model →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }),
		).toBeVisible();

		await page.getByRole("button", { name: "Modeling Strategies" }).click();
		const stratDlg = page.locator("dialog[open]");
		await expect(stratDlg).toBeVisible();
		await stratDlg.getByRole("button", { name: "Save Strategies" }).click();
		await expect(stratDlg).not.toBeVisible();

		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/runs") && res.request().method() === "POST",
			),
			page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }).click(),
		]);
		await expect(page.getByText(/STEP6 · COMPLETED/i)).toBeVisible({
			timeout: 25_000,
		});

		await page.getByRole("button", { name: "Z2", exact: true }).click();
		await expect(page.locator("main").getByText(/hub_/i).first()).toBeVisible({
			timeout: 15_000,
		});
		await shot(page, testInfo, "04_stage3_vault.png");

		await page.getByRole("tab", { name: "Rule Scorecard" }).click();
		await expect(
			page.getByRole("button", { name: /Re-Verify/i }),
		).toBeVisible();

		await page
			.getByRole("tab", { name: "Constraint & Limit Fragility" })
			.click();
		await expect(page.getByText(/Tier-A Structural Fragility/i)).toBeVisible();

		await page.getByRole("tab", { name: "Sample-Row Proof" }).click();
		await page.getByRole("button", { name: "Run Sample-Row Proof" }).click();
		await expect(
			page.locator("main").getByText(/COMPUTED|CACHE_HIT/i),
		).toBeVisible({ timeout: 15_000 });

		// 5. Stage 4: Compile Targets, TargetDdlPanel Filter, DuckDB Materialize + SQL Query, Native WaveSealBar
		await page
			.getByRole("button", { name: "Continue to Compile & Export →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }),
		).toBeVisible();
		await page
			.getByRole("button", { name: /Compile Selected \(duckdb_local\)/i })
			.click();
		await expect(page.getByText(/Generated Files:/i)).toBeVisible({
			timeout: 20_000,
		});
		await page.getByLabel("Filter generated files").fill(".sql");
		await page.getByRole("button", { name: "Materialize Target" }).click();
		await expect(page.getByText(/Loaded \d+ rows/i)).toBeVisible({
			timeout: 25_000,
		});

		const sqlInput = page.getByLabel("DuckDB SQL query");
		await sqlInput.fill(
			"SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw_vault' ORDER BY table_name LIMIT 5",
		);
		await page.getByRole("button", { name: "Run Query" }).click();
		await expect(page.locator("main table tbody tr td").first()).toBeVisible({
			timeout: 10_000,
		});
		await shot(page, testInfo, "05_stage4_export.png");

		// Native <dialog> confirmation on WaveSealBar (zero window.confirm)
		await page.getByRole("button", { name: /Seal Wave \(wave-1\)/i }).click();
		const sealDlg = page.locator("dialog[open]");
		await expect(sealDlg).toBeVisible();
		await sealDlg.getByRole("button", { name: /Confirm Seal/i }).click();
		await expect(page.getByText(/Wave wave-1 sealed/i)).toBeVisible({
			timeout: 10_000,
		});

		// 6. Legacy Route Redirects, Day-2 Hub, Runs & Settings
		await page.goto("/projects/am-ibor-w1/step/5");
		await expect(page).toHaveURL(
			/\/projects\/am-ibor-w1\/concepts\?tab=explorer/,
		);
		await page.goto("/projects/am-ibor-w1/explorer");
		await expect(page).toHaveURL(/\/projects\/am-ibor-w1\/vault\?tab=model/);
		await page.goto("/projects/am-ibor-w1");
		await expect(
			page.getByRole("heading", { name: /Project Hub · am-ibor-w1/i }),
		).toBeVisible();

		await page.getByRole("link", { name: "Runs", exact: true }).click();
		await expect(
			page.getByRole("heading", { name: /Run Explorer/i }),
		).toBeVisible();
		await page.getByRole("link", { name: "Settings", exact: true }).click();
		await expect(
			page.getByRole("heading", { name: /Harness Readiness Diagnostics/i }),
		).toBeVisible();

		guard.assertClean(true);
	});

	test("1024x768 compact desktop viewport preserves Tier-1/Tier-2 navigation & zero overflow", async ({
		page,
	}) => {
		await page.setViewportSize({ width: 1024, height: 768 });
		const guard = attachGuards(page);

		await page.goto("/");
		await assertLayoutAndA11y(page);
		await page
			.getByRole("banner")
			.getByLabel("Project Switcher")
			.selectOption("am-ibor-w1");
		await expect(
			page.getByRole("heading", { name: /Project Hub/i }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		for (const label of [
			/1 Setup & Data/i,
			/2 Business Concepts/i,
			/3 Vault Model & Proof/i,
			/4 Compile & Export/i,
		]) {
			await page.getByRole("link", { name: label }).click();
			await assertLayoutAndA11y(page);
		}
		await page.getByRole("link", { name: "Guide", exact: true }).click();
		await assertLayoutAndA11y(page);
		await page.getByRole("link", { name: "Settings", exact: true }).click();
		await assertLayoutAndA11y(page);

		guard.assertClean(false);
	});

	test("390x844 mobile drawers, touch targets & zero horizontal overflow", async ({
		page,
	}) => {
		await page.setViewportSize({ width: 390, height: 844 });
		const guard = attachGuards(page);

		await page.goto("/projects/am-ibor-w1/setup");
		await expect(
			page.getByRole("button", { name: "Open navigation menu" }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		await page.getByRole("button", { name: "Open navigation menu" }).click();
		const mobileNav = page.locator("#mobile-nav-dialog");
		await expect(mobileNav).toBeVisible();
		await mobileNav.getByRole("link", { name: "Guide" }).click();
		await expect(page).toHaveURL(/\/guide\?tab=intro/);
		await assertLayoutAndA11y(page);

		await page.goto("/projects/am-ibor-w1/concepts");
		await page.getByRole("button", { name: /Stage \d+ of 4/i }).click();
		const stepperDlg = page.locator("#mobile-stepper-dialog");
		await expect(stepperDlg).toBeVisible();
		await stepperDlg.getByRole("link", { name: /4 Compile & Export/i }).click();
		await expect(
			page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		guard.assertClean(false);
	});
});

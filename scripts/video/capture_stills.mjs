import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { delimiter, join, resolve } from "node:path";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const LIVE_TMP = join(REPO_ROOT, ".dev", "s");
const STILLS_DIR = join(REPO_ROOT, ".dev", "video-cache", "live-frames", "stills");
const PORT = 18422;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const PUBLIC_AM_DIR = join(REPO_ROOT, "data", "public_am");

async function waitForHealth(url, timeoutMs = 45_000) {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		try {
			const res = await fetch(url);
			if (res.ok) return;
		} catch {
			// Booting
		}
		await new Promise((r) => setTimeout(r, 250));
	}
	throw new Error(`Timed out waiting for ${url}`);
}

function killTree(proc) {
	if (!proc || proc.exitCode !== null) return;
	if (process.platform === "win32" && proc.pid) {
		spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { stdio: "ignore" });
	} else {
		proc.kill("SIGTERM");
	}
}

async function waitVisible(locator, timeout = 20_000) {
	await locator.waitFor({ state: "visible", timeout });
}

async function apiJson(url, opts = {}) {
	const res = await fetch(url, opts);
	if (!res.ok) {
		throw new Error(`HTTP ${res.status} ${url}: ${await res.text()}`);
	}
	return res.json();
}

async function seedProjectViaApi() {
	await apiJson(`${BASE_URL}/api/v1/projects`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({
			project_id: "am-ibor-w1",
			domain_namespace: "asset_management",
			domain_mode: "fibo",
			baseline_format: "yaml",
		}),
	});

	for (const [kind, relPath] of [
		["sqlite", "public_am/am_sec_treasury_ibor.sqlite"],
		["parquet", "public_am/am_esg_stewardship_proxy.parquet"],
	]) {
		await apiJson(`${BASE_URL}/api/v1/projects/am-ibor-w1/sources`, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				kind,
				uri_or_filename: relPath,
				include_catalog_comments: true,
				sidecar_paths: [],
				profile_timeout_seconds: 30,
			}),
		});
	}

	const mdRes = await fetch(`${BASE_URL}/api/v1/projects/am-ibor-w1/sources`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({
			kind: "markdown",
			uri_or_filename: "public_am/am_stewardship_domain_notes.md",
			include_catalog_comments: true,
			sidecar_paths: [],
			profile_timeout_seconds: 30,
		}),
	});
	if (!mdRes.ok) {
		const fd = new FormData();
		const bytes = readFileSync(join(PUBLIC_AM_DIR, "am_stewardship_domain_notes.md"));
		fd.append(
			"file",
			new Blob([bytes], { type: "text/markdown" }),
			"am_stewardship_domain_notes.md",
		);
		fd.append("kind", "markdown");
		await apiJson(`${BASE_URL}/api/v1/projects/am-ibor-w1/sources/upload`, {
			method: "POST",
			body: fd,
		});
	}

	const sources = await apiJson(`${BASE_URL}/api/v1/projects/am-ibor-w1/sources`);
	if (!Array.isArray(sources) || sources.length !== 3) {
		throw new Error(`Expected 3 attached sources, got ${sources?.length ?? 0}`);
	}
}

async function main() {
	rmSync(LIVE_TMP, { recursive: true, force: true });
	mkdirSync(join(LIVE_TMP, "ws"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "state"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "home"), { recursive: true });
	mkdirSync(STILLS_DIR, { recursive: true });

	const roots = [PUBLIC_AM_DIR, join(LIVE_TMP, "ws"), REPO_ROOT].join(delimiter);
	const serverProc = spawn(
		"uv",
		["run", "--no-sync", "python", join(import.meta.dirname, "seed_live_workbench.py")],
		{
			cwd: REPO_ROOT,
			stdio: "inherit",
			env: {
				...process.env,
				NO_PROXY: "127.0.0.1,localhost,::1",
				no_proxy: "127.0.0.1,localhost,::1",
				PYTHON_KEYRING_BACKEND: "keyring.backends.null.Keyring",
				OPENDV_LIVE_TMP: LIVE_TMP,
				OPENDV_LIVE_PORT: String(PORT),
				OPENDV_HOME: join(LIVE_TMP, "home"),
				XDG_STATE_HOME: join(LIVE_TMP, "state"),
				LOCALAPPDATA: join(LIVE_TMP, "state"),
				OPENDV_WORKSPACE_ROOTS: roots,
			},
		},
	);

	let browser;
	let page;
	try {
		await waitForHealth(`${BASE_URL}/api/v1/health`);
		browser = await chromium.launch({ headless: true });
		const context = await browser.newContext({
			viewport: { width: 1440, height: 810 },
			deviceScaleFactor: 2,
		});
		page = await context.newPage();

		// Seed Stage 1 via REST API before navigating directly to Stage 2
		await seedProjectViaApi();
		await page.goto(`${BASE_URL}/projects/am-ibor-w1/concepts`);
		await waitVisible(page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }));
		await page.getByRole("button", { name: "Discover Business Concepts" }).click();
		await waitVisible(page.getByText(/STEP4 · (HOLD_CHECKPOINTED|COMPLETED)/i), 25_000);
		if (await page.getByText(/STEP4 · HOLD_CHECKPOINTED/i).isVisible()) {
			await page.getByRole("tab", { name: "Draft Glossary & Holds" }).click();
			await page.waitForTimeout(600);
			const submitAns = page.getByRole("button", { name: /Submit Answer/i });
			await waitVisible(submitAns, 10_000);
			await submitAns.scrollIntoViewIfNeeded();
			await page.evaluate(() => window.scrollBy(0, -140));
			await page.waitForTimeout(300);
			await page.screenshot({ path: join(STILLS_DIR, "still-hold.png"), type: "png" });
			await submitAns.click();
		} else {
			await page.getByRole("tab", { name: "Draft Glossary & Holds" }).click();
			await page.waitForTimeout(500);
			await page.screenshot({ path: join(STILLS_DIR, "still-hold.png"), type: "png" });
		}
		await waitVisible(page.getByText(/STEP4 · COMPLETED/i), 25_000);
		await page.getByRole("tab", { name: "Extracted Evidence" }).click();
		await page.waitForTimeout(450);
		await page.getByRole("button", { name: /Accept All Ready/i }).click();
		await page.waitForTimeout(350);
		await page.getByRole("button", { name: "Validate & Save" }).click();
		await page.getByText(/unsaved edit\(s\)/i).waitFor({ state: "hidden", timeout: 15_000 });

		// Stage 3: Build Vault
		await page.getByRole("button", { name: "Continue to Vault Model →" }).click();
		await waitVisible(page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }));
		await page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }).click();
		await waitVisible(page.getByText(/STEP6 · COMPLETED/i), 30_000);

		// Still 2: Zone Flow Graph (Model graph view)
		await page.getByRole("button", { name: "All Zones", exact: true }).click();
		await page.getByRole("button", { name: "Zone Flow Graph", exact: true }).click();
		await page.waitForTimeout(1000);
		await page.evaluate(() => {
			const svg = document.querySelector("main svg");
			if (svg) svg.scrollIntoView({ block: "center" });
			else window.scrollTo(0, 320);
		});
		await page.waitForTimeout(300);
		await page.screenshot({ path: join(STILLS_DIR, "still-graph.png"), type: "png" });

		// Still 3: Lock-In & Constraints review
		await page.getByRole("tab", { name: "Lock-In & Constraints" }).click();
		await page.waitForTimeout(900);
		await page.evaluate(() => {
			const tabs = document.querySelector('[role="tablist"]');
			if (tabs) tabs.scrollIntoView({ block: "start" });
			window.scrollBy(0, -16);
		});
		await page.waitForTimeout(300);
		await page.screenshot({ path: join(STILLS_DIR, "still-constraints.png"), type: "png" });

		// Still 4: 6-Pillar Model Score
		await page.getByRole("tab", { name: "Model Score" }).click();
		await page.waitForTimeout(900);
		await page.evaluate(() => {
			const tabs = document.querySelector('[role="tablist"]');
			if (tabs) tabs.scrollIntoView({ block: "start" });
			window.scrollBy(0, 65);
		});
		await page.waitForTimeout(300);
		await page.screenshot({ path: join(STILLS_DIR, "still-score.png"), type: "png" });

		// Still 5: Stage 4 Compile 11 Targets & Materialize DuckDB
		await page.getByRole("button", { name: "Continue to Compile & Export →" }).click();
		await waitVisible(page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }));
		await page.getByRole("button", { name: /Compile Selected \(duckdb_local\)/i }).click();
		await waitVisible(page.getByText(/Generated Files:/i), 20_000);
		await page.getByRole("button", { name: "Materialize Target", exact: true }).click();
		await waitVisible(page.getByText(/Loaded \d+ rows/i), 25_000);
		await page.evaluate(() => window.scrollTo(0, 180));
		await page.waitForTimeout(350);
		await page.screenshot({ path: join(STILLS_DIR, "still-export.png"), type: "png" });

		console.log(`Captured 5 crisp 2x stills -> ${STILLS_DIR}`);
	} catch (err) {
		if (page) {
			mkdirSync(join(REPO_ROOT, ".dev", "scratch"), { recursive: true });
			await page.screenshot({ path: join(REPO_ROOT, ".dev", "scratch", "stills_err.png") }).catch(() => {});
		}
		throw err;
	} finally {
		if (browser) await browser.close();
		killTree(serverProc);
	}
}

await main();
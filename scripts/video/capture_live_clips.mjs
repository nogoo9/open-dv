import { spawn } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";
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
const LIVE_TMP = join(REPO_ROOT, ".dev", "video-cache", "live-workbench-tmp");
const OUT_ROOT = join(REPO_ROOT, ".dev", "video-cache", "live-frames");
const PORT = 18420;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const PUBLIC_AM_DIR = join(REPO_ROOT, "data", "public_am");

async function waitForHealth(url, timeoutMs = 45_000) {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		try {
			const res = await fetch(url);
			if (res.ok) return;
		} catch {
			// Server still booting
		}
		await new Promise((r) => setTimeout(r, 250));
	}
	throw new Error(`Timed out waiting for ${url}`);
}

function killTree(proc) {
	if (!proc || proc.exitCode !== null) return;
	if (process.platform === "win32" && proc.pid) {
		spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], {
			stdio: "ignore",
		});
	} else {
		proc.kill("SIGTERM");
	}
}

async function waitVisible(locator, timeout = 20_000) {
	await locator.waitFor({ state: "visible", timeout });
}

async function attachPathSource(page, kind, relPath) {
	await page.getByRole("button", { name: "Path / Databricks" }).click();
	await page.getByLabel("Source kind").selectOption(kind);
	await page.getByLabel("Workspace path or URI").fill(relPath);
	await page.getByRole("button", { name: "Attach", exact: true }).click();
	const baseName = relPath.split("/").pop() ?? relPath;
	await waitVisible(page.locator("main table").getByText(baseName).first());
}

async function recordClip(page, clipName, actionFn) {
	const clipDir = join(OUT_ROOT, clipName);
	rmSync(clipDir, { recursive: true, force: true });
	mkdirSync(clipDir, { recursive: true });
	let frameIdx = 0;
	let running = true;

	const sampler = (async () => {
		while (running) {
			const t0 = Date.now();
			try {
				const num = String(frameIdx++).padStart(4, "0");
				await page.screenshot({
					path: join(clipDir, `frame_${num}.jpg`),
					type: "jpeg",
					quality: 88,
				});
			} catch {
				break;
			}
			const elapsed = Date.now() - t0;
			const waitMs = Math.max(10, 67 - elapsed);
			await new Promise((r) => setTimeout(r, waitMs));
		}
	})();

	try {
		await actionFn();
	} finally {
		running = false;
		await sampler;
	}
	console.log(`Recorded ${clipName}: ${frameIdx} live frames -> ${clipDir}`);
}

async function main() {
	rmSync(LIVE_TMP, { recursive: true, force: true });
	mkdirSync(join(LIVE_TMP, "ws"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "state"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "home"), { recursive: true });

	const roots = [PUBLIC_AM_DIR, join(LIVE_TMP, "ws"), REPO_ROOT].join(
		delimiter,
	);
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
	try {
		await waitForHealth(`${BASE_URL}/api/v1/health`);
		browser = await chromium.launch({ headless: true });
		const context = await browser.newContext({
			viewport: { width: 1280, height: 720 },
			deviceScaleFactor: 1,
		});
		const page = await context.newPage();

		// Stage 1 setup
		await page.goto(BASE_URL);
		await page.getByRole("button", { name: "+ New Project" }).click();
		const dlg = page.locator("dialog[open]");
		await waitVisible(dlg);
		await dlg.getByLabel("Project ID").fill("am-ibor-w1");
		await dlg.getByLabel("Domain Namespace").fill("asset_management");
		await dlg.getByLabel("Domain Mode").selectOption("fibo");
		await dlg.getByRole("button", { name: "Create Project" }).click();
		await waitVisible(page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }));

		await attachPathSource(page, "sqlite", "public_am/am_sec_treasury_ibor.sqlite");
		await attachPathSource(page, "parquet", "public_am/am_esg_stewardship_proxy.parquet");
		await page.getByRole("button", { name: /Upload Files?/i }).click();
		await page
			.getByLabel(/Upload source files?/i)
			.setInputFiles(join(PUBLIC_AM_DIR, "am_stewardship_domain_notes.md"));
		await page.getByRole("button", { name: "Upload & Profile" }).click();
		await waitVisible(
			page.locator("main table").getByText(/am_stewardship_domain_notes\.md/).first(),
		);

		// Stage 2 live clip: Discovery + Hold + Extracted Evidence + Ontology Explorer
		await page.getByRole("button", { name: "Continue to Business Concepts →" }).click();
		await waitVisible(
			page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }),
		);

		await recordClip(page, "live-ontology", async () => {
			await page.getByRole("button", { name: "Discover Business Concepts" }).click();
			await waitVisible(page.getByText(/STEP4 · (HOLD_CHECKPOINTED|COMPLETED)/i), 25_000);
			if (await page.getByText(/STEP4 · HOLD_CHECKPOINTED/i).isVisible()) {
				await page.getByRole("tab", { name: "Draft Glossary & Holds" }).click();
				await page.waitForTimeout(700);
				const submitAns = page.getByRole("button", { name: /Submit Answer/i });
				await waitVisible(submitAns, 10_000);
				await submitAns.click();
			}
			await waitVisible(page.getByText(/STEP4 · COMPLETED/i), 25_000);
			await page.getByRole("tab", { name: "Extracted Evidence" }).click();
			await page.waitForTimeout(550);
			await page.getByRole("button", { name: /Accept All Ready/i }).click();
			await page.waitForTimeout(350);
			await page.getByRole("button", { name: "Validate & Save" }).click();
			await page.getByText(/unsaved edit\(s\)/i).waitFor({ state: "hidden", timeout: 15_000 });
			await page.getByRole("tab", { name: "Ontology Explorer" }).click();
			await page.waitForTimeout(800);
		});

		// Stage 3 live clip: Build Vault + Z2 Zones + Rule Scorecard + Sample-Row Proof
		await page.getByRole("button", { name: "Continue to Vault Model →" }).click();
		await waitVisible(page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }));

		await recordClip(page, "live-vault", async () => {
			await page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }).click();
			await waitVisible(page.getByText(/STEP6 · COMPLETED/i), 30_000);
			await page.getByRole("button", { name: "Z2", exact: true }).click();
			await page.waitForTimeout(700);
			await page.evaluate(() => window.scrollTo(0, 0));
			await page.waitForTimeout(200);
			const stage3ShotPng = join(OUT_ROOT, "stage-3-vault-proof.png");
			await page.screenshot({ path: stage3ShotPng, type: "png" });
			const stage3ShotWebp = join(
				REPO_ROOT,
				"apps",
				"opendv-website",
				"public",
				"screenshots",
				"stage-3-vault-proof.webp",
			);
			await new Promise((res, rej) => {
				const ff = spawn(
					"ffmpeg",
					["-y", "-i", stage3ShotPng, "-vf", "scale=1280:720:flags=lanczos", "-quality", "85", stage3ShotWebp],
					{ stdio: ["ignore", "ignore", "pipe"] },
				);
				let err = "";
				ff.stderr.on("data", (d) => {
					err += d.toString();
				});
				ff.on("close", (code) => {
					if (code === 0) res();
					else rej(new Error(`ffmpeg stage3 webp failed (${code}): ${err}`));
				});
			});
			await page.getByRole("tab", { name: "Model Score" }).click();
			await page.waitForTimeout(850);
			await page.getByRole("tab", { name: "Lock-In & Constraints" }).click();
			await page.waitForTimeout(850);
			await page.getByRole("tab", { name: "Sample Proofs" }).click();
			await page.getByRole("button", { name: "Run Sample-Row Proof" }).click();
			await waitVisible(page.locator("main").getByText(/COMPUTED|CACHE_HIT/i), 15_000);
			await page.waitForTimeout(750);
		});

		// Stage 4 live clip: Compile DuckDB + Materialize + Live SQL Query + Wave Seal
		await page.getByRole("button", { name: "Continue to Compile & Export →" }).click();
		await waitVisible(page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }));

		await recordClip(page, "live-export", async () => {
			await page.getByRole("button", { name: /Compile Selected \(duckdb_local\)/i }).click();
			await waitVisible(page.getByText(/Generated Files:/i), 20_000);
			await page.waitForTimeout(550);
			await page.getByRole("button", { name: "Materialize Target", exact: true }).click();
			await waitVisible(page.getByText(/Loaded \d+ rows/i), 25_000);
			const sqlInput = page.getByLabel("DuckDB SQL query");
			await sqlInput.fill(
				"SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw_vault' ORDER BY table_name LIMIT 5",
			);
			await page.getByRole("button", { name: "Run Query" }).click();
			await waitVisible(page.locator("main table tbody tr td").first(), 10_000);
			await page.waitForTimeout(700);
			await page.getByRole("button", { name: /Seal Wave \(wave-1\)/i }).click();
			await waitVisible(page.locator("dialog[open]"), 10_000);
			await page.waitForTimeout(700);
		});
	} finally {
		if (browser) await browser.close();
		killTree(serverProc);
	}
}

await main();

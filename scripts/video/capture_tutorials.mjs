import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const CACHE_ROOT = join(REPO_ROOT, ".dev", "video-cache", "tutorials");
const LIVE_TMP = join(tmpdir(), "odv-tut-wb");
const FRAMES_ROOT = join(CACHE_ROOT, "frames");
const META_OUT = join(CACHE_ROOT, "capture-meta.json");
const PORT = 18421;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const PUBLIC_AM_DIR = join(REPO_ROOT, "data", "public_am");
const VIEWPORT = { width: 1920, height: 1080 };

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

async function waitVisible(locator, timeout = 25_000) {
	await locator.waitFor({ state: "visible", timeout });
}

async function ensureCursor(page) {
	await page.evaluate(() => {
		if (document.getElementById("__tut_cursor")) return;
		const st = document.createElement("style");
		st.textContent = `
			#__tut_cursor {
				position: fixed; left: 960px; top: 540px; width: 22px; height: 22px;
				margin-left: -11px; margin-top: -11px; border-radius: 999px;
				border: 2.5px solid #c96442; background: rgba(201, 100, 66, 0.22);
				box-shadow: 0 2px 10px rgba(20, 20, 19, 0.22);
				pointer-events: none; z-index: 2147483647;
				transition: transform 120ms ease, background 120ms ease;
			}
			#__tut_cursor.clicking {
				transform: scale(1.65); background: rgba(201, 100, 66, 0.45);
			}
		`;
		document.head.appendChild(st);
		const el = document.createElement("div");
		el.id = "__tut_cursor";
		document.body.appendChild(el);
	});
}

async function moveCursorTo(page, locator) {
	await ensureCursor(page);
	await locator.scrollIntoViewIfNeeded().catch(() => {});
	const box = await locator.boundingBox();
	if (!box) return;
	const tx = Math.round(box.x + box.width * 0.5);
	const ty = Math.round(box.y + box.height * 0.5);
	await page.mouse.move(tx, ty, { steps: 10 });
	await page.evaluate(
		([x, y]) => {
			const c = document.getElementById("__tut_cursor");
			if (c) {
				c.style.left = `${x}px`;
				c.style.top = `${y}px`;
			}
		},
		[tx, ty],
	);
	await page.waitForTimeout(160);
}

async function moveAndClick(page, locator) {
	await waitVisible(locator);
	await moveCursorTo(page, locator);
	await page.evaluate(() => {
		document.getElementById("__tut_cursor")?.classList.add("clicking");
	});
	await locator.click();
	await page.waitForTimeout(180);
	await page.evaluate(() => {
		document.getElementById("__tut_cursor")?.classList.remove("clicking");
	});
}

async function attachPathSource(page, kind, relPath) {
	await moveAndClick(page, page.getByRole("button", { name: "Path / Databricks" }));
	await page.getByLabel("Source kind").selectOption(kind);
	await page.getByLabel("Workspace path or URI").fill(relPath);
	const attachBtn = page.getByRole("button", { name: "Attach", exact: true });
	await waitVisible(attachBtn);
	await moveCursorTo(page, attachBtn);
	const respPromise = page.waitForResponse(
		(res) => res.url().includes("/sources") && res.request().method() === "POST",
		{ timeout: 15_000 },
	);
	await page.evaluate(() => {
		document.getElementById("__tut_cursor")?.classList.add("clicking");
	});
	await attachBtn.click();
	const resp = await respPromise;
	if (!resp.ok()) {
		throw new Error(`POST /sources failed (${resp.status()}): ${await resp.text()}`);
	}
	await page.waitForTimeout(180);
	await page.evaluate(() => {
		document.getElementById("__tut_cursor")?.classList.remove("clicking");
	});
	const baseName = relPath.split("/").pop() ?? relPath;
	await waitVisible(page.locator("main table").getByText(baseName).first());
}

async function measureRect(locator) {
	await locator.scrollIntoViewIfNeeded().catch(() => {});
	await locator.page().waitForTimeout(100);
	const box = await locator.boundingBox();
	if (!box) return null;
	const y = Math.max(0, Math.min(920, Math.round(box.y)));
	const maxH = Math.max(120, Math.min(760, 1080 - y));
	return {
		x: Math.max(0, Math.round(box.x)),
		y,
		width: Math.min(1880, Math.max(120, Math.round(box.width))),
		height: Math.min(maxH, Math.max(100, Math.round(box.height))),
	};
}

async function recordBeat(page, cdp, tutId, beatId, fn) {
	const dir = join(FRAMES_ROOT, tutId, beatId);
	rmSync(dir, { recursive: true, force: true });
	mkdirSync(dir, { recursive: true });
	let frameIdx = 0;
	let running = true;
	const tStart = Date.now();
	let zoomRect = null;
	let zoomMs = null;

	const sampler = (async () => {
		while (running) {
			const t0 = Date.now();
			try {
				const num = String(frameIdx++).padStart(4, "0");
				const { data } = await cdp.send("Page.captureScreenshot", {
					format: "jpeg",
					quality: 90,
				});
				writeFileSync(join(dir, `frame_${num}.jpg`), Buffer.from(data, "base64"));
			} catch {
				break;
			}
			const elapsed = Date.now() - t0;
			await new Promise((r) => setTimeout(r, Math.max(8, 70 - elapsed)));
		}
	})();

	const helpers = {
		markZoom: async (locator) => {
			await page.waitForTimeout(260);
			const r = await measureRect(locator);
			if (r) {
				zoomRect = r;
				if (zoomMs === null) zoomMs = Date.now() - tStart;
			}
		},
	};

	try {
		await fn(helpers);
	} finally {
		running = false;
		await sampler;
	}
	const totalMs = Math.max(1, Date.now() - tStart);
	const zoomAtFrac =
		zoomMs === null ? 0.2 : Math.max(0.05, Math.min(0.75, zoomMs / totalMs));
	console.log(
		`Captured ${tutId}/${beatId}: ${frameIdx} frames (${(totalMs / 1000).toFixed(2)}s)` +
			(zoomRect ? ` zoom@${Math.round(zoomAtFrac * 100)}% [${zoomRect.width}x${zoomRect.height}]` : ""),
	);
	return { frameCount: frameIdx, zoomRect, zoomAtFrac: Number(zoomAtFrac.toFixed(3)) };
}

async function scrollTableHorizontal(page, containerLocator) {
	const scroller = containerLocator.locator(".table-scroll-region").first();
	await scroller
		.evaluate(async (el) => {
			const max = Math.max(0, el.scrollWidth - el.clientWidth);
			if (max <= 20) return;
			const target = Math.min(max, 420);
			for (let s = 1; s <= 12; s++) {
				el.scrollLeft = Math.round((target * s) / 12);
				await new Promise((r) => setTimeout(r, 75));
			}
		})
		.catch(() => {});
}

async function runBeat(onlySet, page, cdp, tutId, beatId, fn) {
	if (onlySet && !onlySet.has(tutId)) {
		await fn({ markZoom: async () => {} });
		return null;
	}
	return recordBeat(page, cdp, tutId, beatId, fn);
}

async function main() {
	const onlyArg = process.argv.slice(2).find((a) => a.startsWith("--only="))?.slice(7);
	const onlySet = onlyArg ? new Set(onlyArg.split(",").filter(Boolean)) : null;

	rmSync(LIVE_TMP, { recursive: true, force: true });
	if (!onlySet) rmSync(FRAMES_ROOT, { recursive: true, force: true });
	mkdirSync(join(LIVE_TMP, "ws"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "state"), { recursive: true });
	mkdirSync(join(LIVE_TMP, "home"), { recursive: true });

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

	const captureMeta =
		onlySet && existsSync(META_OUT) ? JSON.parse(readFileSync(META_OUT, "utf-8")) : {};
	const needPostTut4 =
		!onlySet ||
		["tut-05-compile-seal", "tut-06-run-explorer", "tut-07-wave2-evolution"].some((id) =>
			onlySet.has(id),
		);
	const rec = (tId, bId, fn) => runBeat(onlySet, page, cdp, tId, bId, fn);
	let browser;
	let page;
	let cdp;

	try {
		await waitForHealth(`${BASE_URL}/api/v1/health`);
		browser = await chromium.launch({ headless: true });
		const context = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 1 });
		page = await context.newPage();
		cdp = await context.newCDPSession(page);

		// ================= TUTORIAL 1: Setup & Local Source Profiling =================
		if (!onlySet || onlySet.has("tut-01-setup-profiling")) {
			captureMeta["tut-01-setup-profiling"] = {};
		}
		await page.goto(BASE_URL, { waitUntil: "networkidle" });
		await ensureCursor(page);

		{
			const r = await rec(
				"tut-01-setup-profiling",
				"1a-create-mode",
				async () => {
					await moveAndClick(page, page.getByRole("button", { name: "+ New Project" }));
					const dlg = page.locator("dialog[open]");
					await waitVisible(dlg);
					await dlg.getByLabel("Project ID").fill("am-ibor-w1");
					await dlg.getByLabel("Domain Namespace").fill("asset_management");
					await dlg.getByLabel("Domain Mode").selectOption("fibo");
					await moveAndClick(page, dlg.getByRole("button", { name: "Create Project" }));
					await waitVisible(page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }));
					await moveAndClick(page, page.getByRole("button", { name: /Financial \(FIBO Pack/i }));
					await page
						.locator("#hints-box")
						.fill("Institutional filers use filer_cik; issuers use cik. Isolate officer emails in PII satellite.");
					await moveAndClick(page, page.getByRole("button", { name: "Save Hints" }));
					await page.waitForTimeout(450);
				},
			);
			if (r) captureMeta["tut-01-setup-profiling"]["1a-create-mode"] = r;
		}

		{
			const r = await rec(
				"tut-01-setup-profiling",
				"1b-attach-sources",
				async () => {
					await attachPathSource(page, "sqlite", "public_am/am_sec_treasury_ibor.sqlite");
					await attachPathSource(page, "parquet", "public_am/am_esg_stewardship_proxy.parquet");
					await moveAndClick(page, page.getByRole("button", { name: /Upload Files?/i }));
					await page
						.getByLabel(/Upload source files?/i)
						.setInputFiles(join(PUBLIC_AM_DIR, "am_stewardship_domain_notes.md"));
					await moveAndClick(page, page.getByRole("button", { name: "Upload & Profile" }));
					await waitVisible(page.locator("main table").getByText(/am_stewardship_domain_notes\.md/).first());
					await page.waitForTimeout(450);
				},
			);
			if (r) captureMeta["tut-01-setup-profiling"]["1b-attach-sources"] = r;
		}

		{
			const r = await rec(
				"tut-01-setup-profiling",
				"1c-zoom-catalog",
				async ({ markZoom }) => {
					const esgBtn = page.getByRole("button", { name: "am_esg_stewardship_proxy" }).first();
					await moveAndClick(page, esgBtn);
					await waitVisible(page.getByText(/30 rows\)/i));
					const previewSection = page
						.locator("main section.panel", { hasText: /Source & Document Preview/i })
						.first();
					await markZoom(previewSection);
					await page.waitForTimeout(550);
					await scrollTableHorizontal(page, previewSection);
					await page.waitForTimeout(450);
				},
			);
			if (r) captureMeta["tut-01-setup-profiling"]["1c-zoom-catalog"] = r;
		}

		// ================= TUTORIAL 2: Discovery, Holds, Ask FIBO & Evidence =================
		if (!onlySet || onlySet.has("tut-02-ontology-holds")) {
			captureMeta["tut-02-ontology-holds"] = {};
		}
		await moveAndClick(page, page.getByRole("button", { name: "Continue to Business Concepts →" }));
		await waitVisible(page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }));

		for (const [bId, fn] of [
			[
				"2a-discovery-hold",
				async () => {
					await moveAndClick(page, page.getByRole("button", { name: "Discover Business Concepts" }));
					await waitVisible(page.getByText(/STEP4 · HOLD_CHECKPOINTED/i), 25_000);
					await moveAndClick(page, page.getByRole("tab", { name: "Draft Glossary & Holds" }));
					await waitVisible(page.getByText(/Confirm SEC filer identifier/i));
					await page.waitForTimeout(450);
				},
			],
			[
				"2b-zoom-hold",
				async ({ markZoom }) => {
					const holdCard = page.locator("section.card-cream", { hasText: "Question 1 of" }).first();
					await markZoom(holdCard);
					await page.waitForTimeout(1200);
					await moveAndClick(page, page.getByRole("button", { name: /Submit Answer/i }));
					await waitVisible(page.getByText(/STEP4 · COMPLETED/i), 25_000);
					await page.waitForTimeout(450);
				},
			],
			[
				"2c-zoom-graph-a",
				async ({ markZoom }) => {
					await moveAndClick(page, page.getByRole("button", { name: "Ask FIBO", exact: true }));
					await waitVisible(page.getByLabel("FIBO search query"));
					await page.getByLabel("FIBO search query").fill("Financial Security");
					await moveAndClick(page, page.getByRole("button", { name: "Search FIBO" }));
					await waitVisible(page.locator("dialog[open] article.card-subtle").first());
					await page.waitForTimeout(550);
					await moveAndClick(page, page.locator("dialog[open]").getByRole("button", { name: "Close" }));
					await moveAndClick(page, page.getByRole("tab", { name: "Extracted Evidence" }));
					await waitVisible(page.getByRole("button", { name: /Accept All Ready/i }));
					await moveAndClick(page, page.getByRole("button", { name: /Accept All Ready/i }));
					await moveAndClick(page, page.getByRole("button", { name: /^Column Coverage/ }));
					await waitVisible(page.getByRole("heading", { name: /Column Coverage & Exclusions/i }));
					await page.waitForTimeout(550);
					await moveAndClick(page, page.locator("dialog[open]").getByRole("button", { name: "Close" }));
					await moveAndClick(page, page.getByRole("button", { name: "Validate & Save" }));
					await page.getByText(/unsaved edit\(s\)/i).waitFor({ state: "hidden", timeout: 15_000 });
					await moveAndClick(page, page.getByRole("tab", { name: "Ontology Explorer" }));
					await waitVisible(page.getByText("Institutional Filer").first());
					await markZoom(page.locator("main div.explorer-grid").first());
					await page.waitForTimeout(1400);
				},
			],
		]) {
			const r = await rec("tut-02-ontology-holds", bId, fn);
			if (r) captureMeta["tut-02-ontology-holds"][bId] = r;
		}

		// ================= TUTORIAL 3: Build Vault, Z2 PII Split & Rule Scorecard =================
		if (!onlySet || onlySet.has("tut-03-vault-scorecard")) {
			captureMeta["tut-03-vault-scorecard"] = {};
		}
		await moveAndClick(page, page.getByRole("button", { name: "Continue to Vault Model →" }));
		await waitVisible(page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }));

		for (const [bId, fn] of [
			[
				"3a-build-vault",
				async () => {
					await moveAndClick(page, page.getByRole("button", { name: "Modeling Strategies" }));
					await waitVisible(page.getByText(/Modeling Strategies & V6 Proving/i));
					await page.waitForTimeout(550);
					await moveAndClick(page, page.locator("dialog[open]").getByRole("button", { name: "Cancel" }));
					await moveAndClick(page, page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }));
					await waitVisible(page.getByText(/STEP6 · COMPLETED/i), 30_000);
					await page.waitForTimeout(450);
				},
			],
			[
				"3b-zoom-z2-split",
				async ({ markZoom }) => {
					await moveAndClick(page, page.getByRole("button", { name: "Z2", exact: true }));
					await waitVisible(page.getByText("sat_proxy_ballot_pii").first());
					await moveAndClick(page, page.getByRole("button", { name: /sat_proxy_ballot_pii/i }).first());
					await moveAndClick(page, page.getByRole("tab", { name: "Scoped SQL" }));
					await waitVisible(page.locator("main pre").first());
					await markZoom(page.locator("main div.split-grid").first());
					await page.waitForTimeout(1400);
				},
			],
			[
				"3c-zoom-scorecard",
				async ({ markZoom }) => {
					await moveAndClick(page, page.getByRole("tab", { name: "Rule Scorecard" }));
					await waitVisible(page.getByRole("button", { name: "Re-Verify (V6)" }));
					await page.getByLabel("Filter gate").selectOption("V1");
					await page.waitForTimeout(350);
					await page.getByLabel("Filter gate").selectOption("V6b");
					await page.waitForTimeout(350);
					await page.getByLabel("Filter gate").selectOption("");
					await moveAndClick(page, page.getByRole("button", { name: "Re-Verify (V6)" }));
					await waitVisible(page.locator("main table tbody tr").first());
					await markZoom(page.locator("main section.panel").last());
					await page.waitForTimeout(1400);
				},
			],
		]) {
			const r = await rec("tut-03-vault-scorecard", bId, fn);
			if (r) captureMeta["tut-03-vault-scorecard"][bId] = r;
		}

		// ================= TUTORIAL 4: Gate V8 Horizon & Sample-Row DuckDB Proof =================
		if (!onlySet || onlySet.has("tut-04-fragility-proof")) {
			captureMeta["tut-04-fragility-proof"] = {};
		}

		for (const [bId, fn] of [
			[
				"4a-run-horizon",
				async () => {
					await moveAndClick(page, page.getByRole("tab", { name: "Constraint & Limit Fragility" }));
					await waitVisible(page.getByRole("heading", { name: /Tier-B Horizon Review \(V8\)/i }));
					const v8Btn = page.getByRole("button", { name: /Run Horizon Review \(V8\)/i });
					if (await v8Btn.isVisible().catch(() => false)) {
						await moveAndClick(page, v8Btn);
						await waitVisible(page.getByText(/V8 Horizon Verdict/i), 15_000);
					}
					await page.waitForTimeout(450);
				},
			],
			[
				"4b-zoom-fragility",
				async ({ markZoom }) => {
					await page.getByLabel("Filter fragility category").selectOption("HUB_KEY_TIER");
					await page.waitForTimeout(400);
					await page.getByLabel("Filter fragility category").selectOption("");
					await markZoom(page.locator("main section.panel", { hasText: /Tier-A Structural Fragility/i }).first());
					await page.waitForTimeout(1400);
				},
			],
			[
				"4c-zoom-proof",
				async ({ markZoom }) => {
					await moveAndClick(page, page.getByRole("tab", { name: "Sample-Row Proof" }));
					await waitVisible(page.getByRole("button", { name: "Run Sample-Row Proof" }));
					await moveAndClick(page, page.getByRole("button", { name: "Run Sample-Row Proof" }));
					await waitVisible(page.locator("main").getByText(/COMPUTED|CACHE_HIT/i), 20_000);
					const proofPanel = page.locator("main section.panel").last();
					await markZoom(proofPanel);
					await page.waitForTimeout(550);
					await scrollTableHorizontal(page, proofPanel);
					await page.waitForTimeout(550);
				},
			],
		]) {
			const r = await rec("tut-04-fragility-proof", bId, fn);
			if (r) captureMeta["tut-04-fragility-proof"][bId] = r;
		}

		if (!needPostTut4) {
			writeFileSync(META_OUT, JSON.stringify(captureMeta, null, 2), "utf-8");
			console.log(`Updated capture metadata for --only -> ${META_OUT}`);
			return;
		}

		// ================= TUTORIAL 5: Compile 11 Targets, Materialize, Live SQL & Wave Seal =================
		captureMeta["tut-05-compile-seal"] = {};
		await moveAndClick(page, page.getByRole("button", { name: /Continue to Compile/i }));
		await waitVisible(page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }));

		captureMeta["tut-05-compile-seal"]["5a-compile-targets"] = await recordBeat(
			page,
			cdp,
			"tut-05-compile-seal",
			"5a-compile-targets",
			async () => {
				await moveAndClick(page, page.getByRole("button", { name: "Compile All 11 Targets" }));
				await waitVisible(page.getByText(/11\/11 compiled/i), 30_000);
				await moveAndClick(page, page.getByRole("button", { name: /Snowflake/i }));
				await page.waitForTimeout(400);
				await moveAndClick(page, page.getByRole("button", { name: /dbt \(automate_dv\)/i }));
				await page.waitForTimeout(400);
				await moveAndClick(page, page.getByRole("button", { name: /DuckDB Local/i }));
			},
		);

		captureMeta["tut-05-compile-seal"]["5b-zoom-sql"] = await recordBeat(
			page,
			cdp,
			"tut-05-compile-seal",
			"5b-zoom-sql",
			async ({ markZoom }) => {
				await moveAndClick(page, page.getByRole("button", { name: "Materialize Target", exact: true }));
				await waitVisible(page.getByText(/Loaded \d+ rows/i), 25_000);
				await page
					.getByLabel("DuckDB SQL query")
					.fill("SELECT * FROM information_mart.vw_holding_current LIMIT 5");
				await moveAndClick(page, page.getByRole("button", { name: "Run Query" }));
				await waitVisible(page.locator("main table tbody tr td").first(), 10_000);
				await markZoom(page.locator("main div.card", { hasText: "Local DuckDB SQL Runner" }));
				await page.waitForTimeout(1400);
			},
		);

		captureMeta["tut-05-compile-seal"]["5c-zoom-seal"] = await recordBeat(
			page,
			cdp,
			"tut-05-compile-seal",
			"5c-zoom-seal",
			async ({ markZoom }) => {
				await page.evaluate(() => window.scrollTo(0, 0));
				await moveAndClick(page, page.getByRole("button", { name: /Seal Wave \(wave-1\)/i }));
				const dlg = page.locator("dialog[open]");
				await waitVisible(dlg);
				await markZoom(dlg.locator(".dialog-panel"));
				await page.waitForTimeout(1100);
				await moveAndClick(page, dlg.getByRole("button", { name: /Confirm Seal/i }));
				await waitVisible(page.getByText(/Latest Sealed: wave-1/i).first(), 15_000);
				await page.waitForTimeout(550);
			},
		);

		// ================= TUTORIAL 6: Run Explorer, Attempt Diffs & Telemetry =================
		captureMeta["tut-06-run-explorer"] = {};
		await moveAndClick(page, page.getByRole("link", { name: "Runs", exact: true }));
		await waitVisible(page.getByRole("heading", { name: /Run Explorer/i }));

		captureMeta["tut-06-run-explorer"]["6a-timeline"] = await recordBeat(
			page,
			cdp,
			"tut-06-run-explorer",
			"6a-timeline",
			async () => {
				const evBtns = page.locator("main section.card-subtle button");
				const cnt = await evBtns.count();
				if (cnt > 1) await moveAndClick(page, evBtns.first());
				if (cnt > 2) await moveAndClick(page, evBtns.nth(Math.min(2, cnt - 1)));
				await page.waitForTimeout(450);
			},
		);

		captureMeta["tut-06-run-explorer"]["6b-zoom-attempts"] = await recordBeat(
			page,
			cdp,
			"tut-06-run-explorer",
			"6b-zoom-attempts",
			async ({ markZoom }) => {
				await moveAndClick(page, page.getByRole("tab", { name: /Attempt IR & Gate Diffs/i }));
				await waitVisible(page.locator("main section.card-dark"));
				await markZoom(page.locator("main section.card-dark"));
				await page.waitForTimeout(1400);
			},
		);

		captureMeta["tut-06-run-explorer"]["6c-zoom-telemetry"] = await recordBeat(
			page,
			cdp,
			"tut-06-run-explorer",
			"6c-zoom-telemetry",
			async ({ markZoom }) => {
				await moveAndClick(page, page.getByRole("tab", { name: /Broker, OCR & MCP Receipts/i }));
				await page.waitForTimeout(550);
				await moveAndClick(page, page.getByRole("tab", { name: /Redaction & Budget Telemetry/i }));
				await waitVisible(page.getByText(/Tokens Observed/i));
				await markZoom(page.locator("main section.card-dark"));
				await page.waitForTimeout(1400);
			},
		);

		// ================= TUTORIAL 7: Wave 2 Evolution (EU LEI + Bi-Temporal NAV) =================
		captureMeta["tut-07-wave2-evolution"] = {};
		await moveAndClick(page, page.getByRole("link", { name: "Workspace", exact: true }));
		await waitVisible(page.getByRole("button", { name: /\+ Attach New Source/i }));

		captureMeta["tut-07-wave2-evolution"]["7a-attach-wave2"] = await recordBeat(
			page,
			cdp,
			"tut-07-wave2-evolution",
			"7a-attach-wave2",
			async () => {
				await moveAndClick(page, page.getByRole("button", { name: /\+ Attach New Source/i }));
				await waitVisible(page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }));
				await attachPathSource(page, "parquet", "public_am/wave2_eu_custody_lei_and_drift.parquet");
				await attachPathSource(page, "csv", "public_am/wave2_bitemporal_nav_restatements.csv");
				await attachPathSource(page, "csv", "public_am/wave2_ambiguous_otc_collateral.csv");
				await attachPathSource(page, "csv", "public_am/prime_allocations_w2.csv");
				await page.waitForTimeout(450);
			},
		);

		// Commit Wave 2 concepts quietly before recording Beat 7B Wave 2 Vault changes
		await moveAndClick(page, page.getByRole("button", { name: "Continue to Business Concepts →" }));
		await waitVisible(page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }));
		await moveAndClick(page, page.getByRole("button", { name: "Discover Business Concepts" }));
		await page.waitForTimeout(500);
		await waitVisible(page.getByText(/STEP4 · COMPLETED/i), 25_000);
		await moveAndClick(page, page.getByRole("tab", { name: "Extracted Evidence" }));
		await waitVisible(page.getByRole("button", { name: /^Accept All Ready/i }));
		const acceptReadyBtn = page.getByRole("button", { name: /^Accept All Ready/i });
		if (await acceptReadyBtn.isEnabled().catch(() => false)) {
			await moveAndClick(page, acceptReadyBtn);
			await page.waitForTimeout(450);
		}
		const treeItems = page.locator('[role="treeitem"]');
		const itemCount = await treeItems.count();
		for (let idx = 0; idx < itemCount; idx++) {
			const item = treeItems.nth(idx);
			const itemTxt = await item.innerText().catch(() => "");
			if (/Quarantined/i.test(itemTxt)) {
				const disBtn = item.getByRole("button", { name: "Dismiss", exact: true });
				if (await disBtn.isEnabled().catch(() => false)) {
					await disBtn.click();
					await page.waitForTimeout(250);
				}
				continue;
			}
			const accItemBtn = item.getByRole("button", { name: "Accept", exact: true });
			if (await accItemBtn.isEnabled().catch(() => false)) {
				await accItemBtn.click();
				await page.waitForTimeout(250);
			}
		}
		await page.getByRole("button", { name: /^Column Coverage/i }).click();
		const accDlg = page.locator("dialog[open]");
		await waitVisible(accDlg, 10_000);
		await accDlg.getByText("Loading column coverage...").waitFor({ state: "hidden", timeout: 15_000 });
		const confirmSuggBtn = accDlg.getByRole("button", { name: /^Confirm Selected Exclusions/i });
		if (await confirmSuggBtn.isEnabled().catch(() => false)) {
			await confirmSuggBtn.click();
			await page.waitForTimeout(350);
		}
		const needsConfirmSection = accDlg.locator("section").filter({
			has: page.getByRole("heading", { name: /^Needs Confirmation/i }),
		});
		for (let guard = 0; guard < 40; guard++) {
			const cBtn = needsConfirmSection.getByRole("button", { name: "Confirm", exact: true }).first();
			if (!(await cBtn.isVisible().catch(() => false))) break;
			if (!(await cBtn.isEnabled().catch(() => false))) break;
			await cBtn.click();
			await page.waitForTimeout(300);
		}
		const unmappedSection = accDlg.locator("section").filter({
			has: page.getByRole("heading", { name: /^Unmapped Columns/i }),
		});
		for (let guard = 0; guard < 40; guard++) {
			const exBtn = unmappedSection.getByRole("button", { name: "Exclude", exact: true }).first();
			if (!(await exBtn.isVisible().catch(() => false))) break;
			if (!(await exBtn.isEnabled().catch(() => false))) break;
			await exBtn.click();
			const ratInput = unmappedSection
				.locator('input[placeholder*="Steward exclusion rationale"]')
				.first();
			await waitVisible(ratInput, 5_000);
			await ratInput.fill("Steward Wave 2 column exclusion approved for public_am tutorial");
			await unmappedSection.getByRole("button", { name: "Confirm Exclude", exact: true }).first().click();
			await page.waitForTimeout(300);
		}
		await accDlg.getByRole("button", { name: "Close", exact: true }).click();
		await accDlg.waitFor({ state: "hidden", timeout: 5_000 });

		await moveAndClick(page, page.getByRole("button", { name: "Validate & Save" }));
		const w2WaiverBox = page.getByLabel("Grounding waiver rationale");
		await w2WaiverBox.waitFor({ state: "visible", timeout: 6_000 }).catch(() => {});
		if (await w2WaiverBox.isVisible().catch(() => false)) {
			await w2WaiverBox.fill("Steward Wave 2 grounding waiver approved for public_am tutorial");
			await page.getByRole("button", { name: "Confirm Grounding Waiver & Save", exact: true }).click();
		}
		const errBanner = page.locator("main .banner-danger").first();
		if (await errBanner.isVisible().catch(() => false)) {
			throw new Error(`Wave 2 Validate & Save error: ${await errBanner.innerText()}`);
		}
		await page.getByText(/unsaved edit\(s\)/i).waitFor({ state: "hidden", timeout: 15_000 });
		await moveAndClick(page, page.getByRole("button", { name: "Continue to Vault Model →" }));
		await waitVisible(page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }));

		// Disable real_row_proving via UI for Wave 2 fixture as noted in test_loopback_http_and_sse.py
		await page.getByRole("button", { name: "Modeling Strategies" }).click();
		await waitVisible(page.getByText(/V6 Real Masked Source Row Proving/i));
		await page.getByLabel("V6 Real Masked Source Row Proving").uncheck();
		await page.getByRole("button", { name: "Save Strategies" }).click();
		await page.locator("dialog[open]").waitFor({ state: "hidden", timeout: 10_000 });

		captureMeta["tut-07-wave2-evolution"]["7b-zoom-w002"] = await recordBeat(
			page,
			cdp,
			"tut-07-wave2-evolution",
			"7b-zoom-w002",
			async ({ markZoom }) => {
				await moveAndClick(page, page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }));
				await page.waitForTimeout(600);
				await waitVisible(page.getByText(/STEP6 · COMPLETED/i), 30_000);
				await page.waitForTimeout(450);
				await moveAndClick(page, page.getByRole("button", { name: "Current Wave Changes Only" }));
				await page.waitForTimeout(450);
				await moveAndClick(page, page.getByRole("button", { name: "Z2", exact: true }));
				await waitVisible(page.getByText("sat_nav_bitemp").first());
				await moveAndClick(page, page.getByRole("button", { name: /sat_nav_bitemp/i }).first());
				await markZoom(page.locator("main div.split-grid").first());
				await page.waitForTimeout(1400);
			},
		);

		captureMeta["tut-07-wave2-evolution"]["7c-zoom-nav-query"] = await recordBeat(
			page,
			cdp,
			"tut-07-wave2-evolution",
			"7c-zoom-nav-query",
			async ({ markZoom }) => {
				await moveAndClick(page, page.getByRole("button", { name: /Continue to Compile/i }));
				await waitVisible(page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }));
				await moveAndClick(page, page.getByRole("button", { name: /Compile Selected \(duckdb_local\)/i }));
				await waitVisible(page.getByText(/wave wave-2|wave 2/i).first(), 20_000).catch(() => {});
				await moveAndClick(page, page.getByRole("button", { name: "Materialize Target", exact: true }));
				await waitVisible(page.getByText(/\(wave 2/i), 25_000);
				await page
					.getByLabel("DuckDB SQL query")
					.fill(
						"SELECT s.applied_dts, s.nav_per_share, s.restatement_reason FROM raw_vault.hub_fund_nav h JOIN raw_vault.sat_nav_bitemp s ON s.hk_fund_nav = h.hk_fund_nav WHERE h.fund_code = 'AM-CORE-EQ' AND h.share_class = 'INST_A' AND h.as_of_date = DATE '2026-10-20' ORDER BY s.applied_dts ASC",
					);
				await moveAndClick(page, page.getByRole("button", { name: "Run Query" }));
				await waitVisible(page.getByText(/216\.28|DIVIDEND_ACCRUAL_RESTATEMENT/).first(), 10_000);
				await markZoom(page.locator("main div.card", { hasText: "Local DuckDB SQL Runner" }));
				await page.waitForTimeout(1500);
			},
		);

		writeFileSync(META_OUT, JSON.stringify(captureMeta, null, 2), "utf-8");
		console.log(`Saved capture metadata -> ${META_OUT}`);
	} finally {
		if (browser) await browser.close();
		killTree(serverProc);
	}
}

await main();

import { type ChildProcessWithoutNullStreams, spawn } from "node:child_process";
import {
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	rmSync,
	statSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, expect, type Page } from "@playwright/test";

const e2eDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(e2eDir, "../..");
const publicAmDir = resolve(repoRoot, "data/public_am");
const PORT = 8420;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const PROVIDER = process.env.OPENDV_LIVE_PROVIDER ?? "agy";

interface HostFileSnapshot {
	name: string;
	size: number;
	mtimeMs: number;
}

function snapshotDir(dir: string): HostFileSnapshot[] {
	if (!dir || !existsSync(dir)) return [];
	return readdirSync(dir)
		.sort()
		.map((name) => {
			const st = statSync(join(dir, name));
			return { name, size: st.size, mtimeMs: st.mtimeMs };
		});
}

async function waitForHealth(url: string, timeoutMs: number): Promise<void> {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		try {
			const res = await fetch(url);
			if (res.ok) return;
		} catch {
			// Server still booting
		}
		await new Promise((r) => setTimeout(r, 300));
	}
	throw new Error(`Timed out waiting for ${url}`);
}

async function assertCleanLayout(page: Page, label: string): Promise<void> {
	const m = await page.evaluate(() => ({
		scrollWidth: document.documentElement.scrollWidth,
		innerWidth: window.innerWidth,
	}));
	expect(
		m.scrollWidth,
		`${label}: horizontal overflow ${m.scrollWidth} > ${m.innerWidth}`,
	).toBeLessThanOrEqual(m.innerWidth);
}

async function killChild(proc: ChildProcessWithoutNullStreams): Promise<void> {
	if (proc.exitCode !== null) return;
	if (process.platform === "win32" && proc.pid) {
		spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], {
			stdio: "ignore",
		});
	} else {
		proc.kill("SIGTERM");
	}
	await new Promise<void>((res) => {
		const timer = setTimeout(res, 3_000);
		proc.once("exit", () => {
			clearTimeout(timer);
			res();
		});
	});
}

async function resolveStep4IfHolding(page: Page): Promise<void> {
	const ansBtn = page.getByRole("button", {
		name: "Submit Answer",
	});
	if (await ansBtn.isVisible().catch(() => false)) {
		const nextQ = page.getByRole("button", { name: "Next", exact: true });
		for (let q = 0; q < 10; q++) {
			const customBox = page.getByPlaceholder(
				"Enter plain-English Steward guidance...",
			);
			if (await customBox.isVisible().catch(() => false)) {
				const curVal = await customBox.inputValue();
				if (!curVal.trim()) {
					await customBox.fill(
						"Confirm primary natural business identifier per source schema.",
					);
				}
			}
			if (await nextQ.isEnabled().catch(() => false)) {
				await nextQ.click();
				await page.waitForTimeout(100);
			} else {
				break;
			}
		}
		await expect(ansBtn).toBeEnabled({ timeout: 10_000 });
		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/answers") && res.request().method() === "POST",
			),
			ansBtn.click(),
		]);
		await page.waitForTimeout(500);
	}
	const resumeBtn = page.getByRole("button", { name: "▶ Resume Discovery →" });
	if (await resumeBtn.isVisible().catch(() => false)) {
		await resumeBtn.click();
		await page.waitForTimeout(500);
	}
}

async function resolveStep6IfHolding(page: Page): Promise<void> {
	const decTab = page.locator("#guided-tab-decisions");
	if (await decTab.isVisible().catch(() => false)) {
		await decTab.click();
	}
	const holdBtn = page
		.getByRole("button", { name: /Submit Choice & Resume/i })
		.first();
	if (await holdBtn.isVisible().catch(() => false)) {
		const firstRadio = page.locator("main input[type='radio']").first();
		if (await firstRadio.isVisible().catch(() => false)) {
			await firstRadio.check();
		}
		const customHold = page
			.getByPlaceholder("Or write a custom answer...")
			.first();
		if (await customHold.isVisible().catch(() => false)) {
			await customHold.fill(
				"Use holding_id for hub_holding_13f BK, non-null ticker for hub_security BK (never nullable cusip), and composite (series_id, observation_date) or MAS mode with child_dependent_keys observation_date for treasury_rates; NEVER put hk_* in Link source_bindings[*].col_mappings (put raw source column names in participants[*].source_col_names and empty or identical raw column mappings in link col_mappings); omit applied_dts_col, observation_date, and BKs from Satellite attributes; keep clarification_questions empty.",
			);
		}
		await expect(holdBtn).toBeEnabled({ timeout: 10_000 });
		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/decisions") && res.request().method() === "POST",
			),
			holdBtn.click(),
		]);
		await page.waitForTimeout(500);
		return;
	}
	const horBtn = page
		.getByRole("button", { name: /Confirm Business Choice & Certify Wave/i })
		.first();
	if (await horBtn.isVisible().catch(() => false)) {
		const firstOpt = page.locator("main article input[type='radio']").first();
		if (await firstOpt.isVisible().catch(() => false)) {
			await firstOpt.check();
		}
		await expect(horBtn).toBeEnabled({ timeout: 10_000 });
		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/horizon") && res.request().method() === "POST",
			),
			horBtn.click(),
		]);
		await page.waitForTimeout(500);
	}
}

async function runLiveSmoke(): Promise<void> {
	const hostLocalOpendv = join(process.env.LOCALAPPDATA ?? "", "opendv");
	const hostBefore = snapshotDir(hostLocalOpendv);

	try {
		const alreadyUp = await fetch(`${BASE_URL}/api/v1/health`);
		if (alreadyUp.ok) {
			throw new Error(`Port ${PORT} is already in use before live smoke`);
		}
	} catch (err) {
		if (err instanceof Error && err.message.includes("already in use")) {
			throw err;
		}
	}

	const liveTmp = mkdtempSync(join(tmpdir(), "opendv_live_"));
	const ws = join(liveTmp, "ws");
	const st = join(liveTmp, "state");
	const homeDir = join(liveTmp, "opendv_home");
	mkdirSync(join(ws, "public_am"), { recursive: true });
	mkdirSync(st, { recursive: true });
	mkdirSync(homeDir, { recursive: true });
	cpSync(
		join(publicAmDir, "am_sec_treasury_ibor.sqlite"),
		join(ws, "public_am", "am_sec_treasury_ibor.sqlite"),
	);
	cpSync(
		join(publicAmDir, "am_stewardship_domain_notes.md"),
		join(ws, "public_am", "am_stewardship_domain_notes.md"),
	);

	const serverPy = [
		"import os, pathlib, uvicorn",
		"from opendv.api import create_app",
		"from opendv.models import WorkspaceSettings",
		"from opendv.service.app_service import OpenDVService",
		'tmp = pathlib.Path(os.environ["OPENDV_LIVE_TMP"])',
		'svc = OpenDVService(tmp / "ws", state_dir=tmp / "state", harness=None)',
		`svc.update_settings(WorkspaceSettings(secret_backend="user_state_file", harness_provider=${JSON.stringify(PROVIDER)}, timeout_seconds=360))`,
		`uvicorn.run(create_app(svc), host="127.0.0.1", port=${PORT}, log_level="warning")`,
	].join("\n");

	const proc = spawn(
		"uv",
		["run", "--project", repoRoot, "python", "-c", serverPy],
		{
			cwd: repoRoot,
			env: {
				...process.env,
				NO_PROXY: "127.0.0.1,localhost,::1",
				no_proxy: "127.0.0.1,localhost,::1",
				PYTHON_KEYRING_BACKEND: "keyring.backends.null.Keyring",
				OPENDV_LIVE_TMP: liveTmp,
				OPENDV_HOME: homeDir,
				XDG_STATE_HOME: st,
				OPENDV_WORKSPACE_ROOTS: [ws, repoRoot].join(delimiter),
			},
		},
	);
	const serverLogs: string[] = [];
	proc.stdout.on("data", (d: Buffer) => serverLogs.push(d.toString()));
	proc.stderr.on("data", (d: Buffer) => serverLogs.push(d.toString()));

	const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
	const browser = await chromium.launch({
		...(executablePath ? { executablePath } : {}),
		headless: true,
	});

	const consoleErrors: string[] = [];
	const pageErrors: string[] = [];
	const badResponses: { url: string; status: number }[] = [];

	try {
		await waitForHealth(`${BASE_URL}/api/v1/health`, 30_000);
		const context = await browser.newContext({
			viewport: { width: 1440, height: 920 },
			acceptDownloads: true,
		});
		const page = await context.newPage();
		page.on("console", (msg) => {
			if (
				msg.type() === "error" &&
				!/status of 404 \(Not Found\)/i.test(msg.text())
			) {
				consoleErrors.push(msg.text());
			}
		});
		page.on("pageerror", (err) => pageErrors.push(err.message));
		page.on("response", (res) => {
			const isTransientPreview404 =
				res.status() === 404 && /\/runs\/[^/]+\/preview(\?|$)/.test(res.url());
			if (res.status() >= 400 && !isTransientPreview404) {
				badResponses.push({ url: res.url(), status: res.status() });
			}
		});

		try {
			await page.goto(BASE_URL);
			await expect(
				page.getByRole("heading", { name: /Open-DV Data Vault Workbench/i }),
			).toBeVisible();

			// Stage 1: Create Project & Attach Sources
			await page.getByRole("button", { name: "+ New Project" }).click();
			const createDlg = page.locator("dialog[open]");
			await createDlg.getByLabel("Project ID").fill("live-smoke-am");
			await createDlg.getByLabel("Domain Namespace").fill("asset_management");
			await createDlg.getByRole("button", { name: "Create Project" }).click();
			await expect(
				page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }),
			).toBeVisible({ timeout: 15_000 });

			await page.getByRole("button", { name: "Path / Databricks" }).click();
			await page.getByLabel("Source kind").selectOption("sqlite");
			await page
				.getByLabel("Workspace path or URI")
				.fill("public_am/am_sec_treasury_ibor.sqlite");
			await page.getByRole("button", { name: "Attach", exact: true }).click();
			await expect(
				page
					.locator("main table")
					.getByText(/am_sec_treasury_ibor\.sqlite/)
					.first(),
			).toBeVisible({ timeout: 15_000 });

			await page.getByRole("button", { name: "Upload Files" }).click();
			await page
				.getByLabel("Upload source files")
				.setInputFiles(join(ws, "public_am", "am_stewardship_domain_notes.md"));
			await expect(
				page.locator("main .pill").getByText("1 file selected"),
			).toBeVisible();
			await page.getByRole("button", { name: "Upload & Profile" }).click();
			await expect(
				page
					.locator("main table")
					.getByText(/am_stewardship_domain_notes\.md/)
					.first(),
			).toBeVisible({ timeout: 20_000 });

			await page
				.locator("#hints-box")
				.fill(
					"Propose canonical concepts directly backed by the attached SQLite tables: holdings_13f (BK=holding_id), institutional_filers (BK=filer_cik), issuers (BK=cik), securities (BK=ticker; mark nullable cusip as non-BK is_business_key=False without SAL split in W1), treasury_rates (composite BK=(series_id, observation_date)), yield_curves (BK=curve_id). Record each BK grain and note am_stewardship_domain_notes.md inside concept descriptions without emitting AddSourceCitation ops, keep logical_type strictly within UTF8_STRING/INT64/DATE32/BOOLEAN (NEVER FLOAT64 or DOUBLE), and avoid holds or unbacked concepts.",
				);
			await page.getByRole("button", { name: "Save Hints" }).click();

			// Stage 2: Business Concepts Discovery
			await page
				.getByRole("button", { name: "Continue to Business Concepts →" })
				.click();
			const [constructResp] = await Promise.all([
				page.waitForResponse(
					(res) =>
						/\/api\/v1\/projects\/live-smoke-am\/ontology\/construct(\?|$)/.test(
							res.url(),
						) && res.request().method() === "POST",
				),
				page
					.getByRole("button", { name: "Discover Business Concepts" })
					.click(),
			]);
			const run4 = (await constructResp.json()) as { run_id: string };
			console.log(`[live_smoke] Discovery started: ${run4.run_id}`);
			const raise4Btn = page.getByRole("button", {
				name: "+ Budget",
				exact: true,
			});
			await raise4Btn
				.waitFor({ state: "visible", timeout: 5_000 })
				.catch(() => {});
			if (await raise4Btn.isVisible().catch(() => false)) {
				await raise4Btn.click();
				const dlg4 = page.locator("dialog[open]");
				const timeout4 = dlg4.getByLabel("+Timeout (s)");
				await timeout4
					.waitFor({ state: "visible", timeout: 3_000 })
					.catch(() => {});
				if (await timeout4.isVisible().catch(() => false)) {
					await timeout4.fill("600");
					await dlg4
						.getByRole("button", {
							name: "Apply Budget Increase",
							exact: true,
						})
						.click();
					await timeout4
						.waitFor({ state: "hidden", timeout: 5_000 })
						.catch(() => {});
					console.log("[live_smoke] Step 4 budget raised (+600s)");
				}
			}

			const deadline4 = Date.now() + 900_000;
			let step4Status = "";
			let lastLogged4 = "";
			while (Date.now() < deadline4) {
				const r = await page.request.get(
					`${BASE_URL}/api/v1/projects/live-smoke-am/ontology/runs/${run4.run_id}`,
				);
				const payload = (await r.json()) as { status?: string; error?: string };
				step4Status = payload.status ?? "";
				if (step4Status !== lastLogged4) {
					console.log(`[live_smoke] Step 4 status: ${step4Status}`);
					lastLogged4 = step4Status;
				}
				if (step4Status === "COMPLETED") break;
				if (step4Status === "FAILED") {
					const evs = await page.request
						.get(
							`${BASE_URL}/api/v1/projects/live-smoke-am/runs/${run4.run_id}/logs`,
						)
						.then((lr) => lr.text())
						.catch(() => "");
					throw new Error(
						`Step 4 live run failed: ${JSON.stringify(payload)} logs=${evs.slice(-1500)}`,
					);
				}
				if (step4Status === "HOLD_CHECKPOINTED") {
					await resolveStep4IfHolding(page);
				}
				await page.waitForTimeout(1_000);
			}
			expect(step4Status, "Stage 2 live discovery should complete").toBe(
				"COMPLETED",
			);

			// Stage 2 Steward Review: Promote staged concepts, confirm column coverage, and commit ontology
			await page.getByRole("tab", { name: "Extracted Evidence" }).click();
			await expect(
				page.getByRole("heading", { name: /Staged Extraction Inbox/i }),
			).toBeVisible({ timeout: 15_000 });
			const acceptReadyBtn = page.getByRole("button", {
				name: /^Accept All Ready/i,
			});
			await page.waitForTimeout(500);
			if (await acceptReadyBtn.isEnabled().catch(() => false)) {
				await acceptReadyBtn.click();
				await page.waitForTimeout(500);
			}
			const treeItems = page.locator('[role="treeitem"]');
			const itemCount = await treeItems.count();
			for (let idx = 0; idx < itemCount; idx++) {
				const item = treeItems.nth(idx);
				const itemTxt = await item.innerText().catch(() => "");
				if (/Quarantined/i.test(itemTxt)) {
					const disBtn = item.getByRole("button", {
						name: "Dismiss",
						exact: true,
					});
					if (await disBtn.isEnabled().catch(() => false)) {
						await disBtn.click();
						await page.waitForTimeout(300);
					}
					continue;
				}
				const accItemBtn = item.getByRole("button", {
					name: "Accept",
					exact: true,
				});
				if (await accItemBtn.isEnabled().catch(() => false)) {
					await accItemBtn.click();
					await page.waitForTimeout(300);
				}
			}

			await page.getByRole("button", { name: /^Column Coverage/i }).click();
			const accDlg = page.locator("dialog[open]");
			await expect(accDlg).toBeVisible({ timeout: 10_000 });
			await expect(
				accDlg.getByText("Loading column coverage..."),
			).not.toBeVisible({ timeout: 15_000 });

			const confirmSuggBtn = accDlg.getByRole("button", {
				name: /^Confirm Selected Exclusions/i,
			});
			if (await confirmSuggBtn.isEnabled().catch(() => false)) {
				await confirmSuggBtn.click();
				await page.waitForTimeout(400);
			}

			const needsConfirmSection = accDlg.locator("section").filter({
				has: page.getByRole("heading", { name: /^Needs Confirmation/i }),
			});
			for (let guard = 0; guard < 40; guard++) {
				const cBtn = needsConfirmSection
					.getByRole("button", { name: "Confirm", exact: true })
					.first();
				if (!(await cBtn.isVisible().catch(() => false))) break;
				if (!(await cBtn.isEnabled().catch(() => false))) break;
				await cBtn.click();
				await page.waitForTimeout(350);
			}

			const unmappedSection = accDlg.locator("section").filter({
				has: page.getByRole("heading", { name: /^Unmapped Columns/i }),
			});
			for (let guard = 0; guard < 40; guard++) {
				const exBtn = unmappedSection
					.getByRole("button", { name: "Exclude", exact: true })
					.first();
				if (!(await exBtn.isVisible().catch(() => false))) break;
				if (!(await exBtn.isEnabled().catch(() => false))) break;
				await exBtn.click();
				const ratInput = unmappedSection
					.locator('input[placeholder*="Steward exclusion rationale"]')
					.first();
				await expect(ratInput).toBeVisible({ timeout: 5_000 });
				await ratInput.fill(
					"Steward live smoke column exclusion approved for wave-1",
				);
				await unmappedSection
					.getByRole("button", { name: "Confirm Exclude", exact: true })
					.first()
					.click();
				await page.waitForTimeout(350);
			}

			await expect(
				accDlg.getByText(/Ready to validate and save\./i),
			).toBeVisible({ timeout: 15_000 });
			await accDlg.getByRole("button", { name: "Close", exact: true }).click();
			await expect(accDlg).not.toBeVisible({ timeout: 5_000 });

			await page
				.getByRole("button", { name: "Validate & Save", exact: true })
				.click();
			const waiverBox = page.getByLabel("Grounding waiver rationale");
			await waiverBox
				.waitFor({ state: "visible", timeout: 4_000 })
				.catch(() => {});
			if (await waiverBox.isVisible().catch(() => false)) {
				await waiverBox.fill(
					"Steward live smoke grounding waiver approved for public_am wave-1",
				);
				await page
					.getByRole("button", {
						name: "Confirm Grounding Waiver & Save",
						exact: true,
					})
					.click();
			}
			await expect(page.getByText(/unsaved edit\(s\)/i)).not.toBeVisible({
				timeout: 15_000,
			});
			await expect(page.locator("main")).not.toContainText(/v0\.0\.0/i, {
				timeout: 15_000,
			});
			console.log("[live_smoke] Stage 2 ontology committed");

			await expect(
				page.getByRole("button", { name: "Continue to Vault Model →" }),
			).toBeEnabled({ timeout: 15_000 });

			// Stage 3 Live Synthesis
			await page
				.getByRole("button", { name: "Continue to Vault Model →" })
				.click();
			await expect(
				page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }),
			).toBeVisible();
			await page
				.getByLabel("Build Policy", { exact: true })
				.selectOption("fast");
			let run6 = { run_id: "" };
			let step6Status = "";
			const deadline6 = Date.now() + 1_500_000;
			for (let step6Try = 0; step6Try < 2; step6Try++) {
				const buildBtn = page.getByRole("button", {
					name: /Build Vault|Rebuild Vault/i,
				});
				await expect(buildBtn).toBeEnabled({ timeout: 10_000 });
				const [run6Resp] = await Promise.all([
					page.waitForResponse(
						(res) =>
							/\/api\/v1\/projects\/live-smoke-am\/runs(\?|$)/.test(
								res.url(),
							) && res.request().method() === "POST",
					),
					buildBtn.click(),
				]);
				run6 = (await run6Resp.json()) as { run_id: string };
				console.log(`[live_smoke] Vault build started: ${run6.run_id}`);
				const hintBtn = page.getByRole("button", {
					name: "Send Hint",
					exact: true,
				});
				await hintBtn
					.waitFor({ state: "visible", timeout: 5_000 })
					.catch(() => {});
				if (await hintBtn.isVisible().catch(() => false)) {
					await hintBtn.click();
					const hintDlg = page.locator("dialog[open]");
					const hintBox = hintDlg.getByLabel("Steward Hint");
					await hintBox
						.waitFor({ state: "visible", timeout: 3_000 })
						.catch(() => {});
					if (await hintBox.isVisible().catch(() => false)) {
						await hintBox.fill(
							"CRITICAL: On EVERY LinkParticipantSpec set fk_col_name to hk_<hub_slug> (NEVER raw column names like holding_id, filer_cik, cusip, or cik). Every Hub in a Link MUST also include a source_bindings entry on that Link table: hub_institutionalfiler binds institutional_filers and holdings_13f (filer_cik); hub_issuer binds issuers and securities (cik); hub_security uses non-null ticker as BK (never cusip) and binds securities and holdings_13f (ticker). Use composite BK (series_id, observation_date) or MAS mode for treasury_rates, curve_id for yield_curves, keep justifications empty, and return empty clarification_questions.",
						);
						await hintDlg
							.getByRole("button", { name: "Send Hint", exact: true })
							.click();
						await hintBox
							.waitFor({ state: "hidden", timeout: 5_000 })
							.catch(() => {});
						console.log("[live_smoke] Step 6 hint sent");
					}
				}

				const raiseBtn = page.getByRole("button", {
					name: "+ Budget",
					exact: true,
				});
				if (await raiseBtn.isVisible().catch(() => false)) {
					await raiseBtn.click();
					const raiseDlg = page.locator("dialog[open]");
					const timeoutInput = raiseDlg.getByLabel("+Timeout (s)");
					await timeoutInput
						.waitFor({ state: "visible", timeout: 3_000 })
						.catch(() => {});
					if (await timeoutInput.isVisible().catch(() => false)) {
						await timeoutInput.fill("600");
						await raiseDlg
							.getByRole("button", {
								name: "Apply Budget Increase",
								exact: true,
							})
							.click();
						await timeoutInput
							.waitFor({ state: "hidden", timeout: 5_000 })
							.catch(() => {});
						console.log("[live_smoke] Step 6 budget raised (+600s)");
					}
				}

				step6Status = "";
				let lastLogged6 = "";
				let acceptedBest = false;
				while (Date.now() < deadline6) {
					const r = await page.request.get(
						`${BASE_URL}/api/v1/projects/live-smoke-am/runs/${run6.run_id}`,
					);
					const payload = (await r.json()) as {
						status?: string;
						phase?: string;
						attempt?: number;
						budget_turns_used?: number;
						error?: string;
					};
					step6Status = payload.status ?? "";
					const progressKey = `${step6Status}|${payload.phase ?? ""}|a${payload.attempt ?? 0}|t${payload.budget_turns_used ?? 0}`;
					if (progressKey !== lastLogged6) {
						console.log(`[live_smoke] Step 6: ${progressKey}`);
						lastLogged6 = progressKey;
					}
					if (step6Status === "COMPLETED") break;
					if (step6Status === "UNCERTIFIED_DRAFT" && !acceptedBest) {
						const accBtn = page.getByRole("button", { name: /Accept Best/i });
						if (await accBtn.isEnabled().catch(() => false)) {
							await accBtn.click();
							acceptedBest = true;
							await page.waitForTimeout(1_000);
							continue;
						}
					}
					if (step6Status === "FAILED" || step6Status === "UNCERTIFIED_DRAFT") {
						const mainTxt = await page
							.locator("main")
							.innerText()
							.catch(() => "");
						if (
							step6Status === "FAILED" &&
							step6Try === 0 &&
							/Invalid JSON|invalid structured output/i.test(mainTxt)
						) {
							console.warn(
								"[live_smoke] Retrying Step 6 once after transient LLM invalid JSON",
							);
							break;
						}
						const attSummary = await page.request
							.get(
								`${BASE_URL}/api/v1/projects/live-smoke-am/runs/${run6.run_id}/attempts`,
							)
							.then(async (ar) => {
								const list = (await ar.json()) as Array<{
									attempt?: number;
									energy_e?: number;
									diagnostics?: unknown[];
								}>;
								return JSON.stringify(
									list.map((a) => ({
										attempt: a.attempt,
										energy_e: a.energy_e,
										diagnostics: a.diagnostics,
									})),
								);
							})
							.catch(() => "");
						throw new Error(
							`Step 6 live run ended with ${step6Status}: ${JSON.stringify(payload)} attempts=${attSummary.slice(0, 6000)}`,
						);
					}
					if (step6Status === "HOLD_CHECKPOINTED") {
						await resolveStep6IfHolding(page);
					}
					await page.waitForTimeout(1_500);
				}
				if (step6Status === "COMPLETED") break;
			}
			expect(step6Status, "Stage 3 vault build should complete").toBe(
				"COMPLETED",
			);
			await expect(page.locator("main")).not.toContainText(
				"Vault IR: Not built",
				{ timeout: 20_000 },
			);

			// Exercise PR 1 + PR 2 Model Score, Opt-In Pre-Seal Brief, and Lock-In & Constraints tabs
			await page.getByRole("tab", { name: /Model Score/i }).click();
			await expect(
				page.getByRole("button", {
					name: /Generate Pre-Seal Brief/i,
				}),
			).toBeEnabled({ timeout: 20_000 });
			await assertCleanLayout(page, "Live Model Score");
			const [briefResp] = await Promise.all([
				page.waitForResponse(
					(res) =>
						/\/vault\/score\/brief(\?|$)/.test(res.url()) &&
						res.request().method() === "POST",
					{ timeout: 120_000 },
				),
				page.getByRole("button", { name: /Generate Pre-Seal Brief/i }).click(),
			]);
			expect(briefResp.status(), "POST /vault/score/brief status").toBe(200);
			await expect(page.getByText(/cache:\s*miss/i)).toBeVisible({
				timeout: 15_000,
			});
			await expect(
				page.getByRole("heading", { name: "Executive Summary" }),
			).toBeVisible({ timeout: 10_000 });

			await page.getByRole("tab", { name: /Lock-In & Constraints/i }).click();
			await expect(
				page.getByRole("heading", {
					name: /Lock-In & Structural Constraints/i,
				}),
			).toBeVisible({ timeout: 15_000 });
			await assertCleanLayout(page, "Live Constraints");

			await expect(
				page.getByRole("button", { name: "Continue to Compile & Export →" }),
			).toBeEnabled({ timeout: 20_000 });

			// Stage 4 duckdb_local Compile -> Materialize -> Real SQL Query
			await page
				.getByRole("button", { name: "Continue to Compile & Export →" })
				.click();
			const compileBtn = page.getByRole("button", {
				name: /Compile Selected \(duckdb_local\)/i,
			});
			await expect(compileBtn).toBeEnabled({ timeout: 20_000 });
			await compileBtn.click();
			await expect(
				page.getByText(/Generated Files:\s*\([1-9]\d*\)/i),
			).toBeVisible({
				timeout: 20_000,
			});
			const matBtn = page.getByRole("button", {
				name: "Materialize Target",
				exact: true,
			});
			await expect(matBtn).toBeEnabled({ timeout: 10_000 });
			await matBtn.click();
			await expect(page.getByText(/Loaded \d+ rows/i)).toBeVisible({
				timeout: 30_000,
			});

			const sqlBox = page.getByLabel("DuckDB SQL query");
			await sqlBox.fill(
				"SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw_vault' AND table_name LIKE 'hub_%' ORDER BY table_name",
			);
			await page.getByRole("button", { name: "Run Query" }).click();
			const firstHubCell = page.locator("main table tbody tr td").first();
			await expect(firstHubCell).toHaveText(/^hub_/, { timeout: 15_000 });
			const firstHub = (await firstHubCell.innerText()).trim();
			expect(firstHub).toMatch(/^hub_/);

			await sqlBox.fill(
				`SELECT COUNT(*) AS row_count FROM raw_vault.${firstHub}`,
			);
			await page.getByRole("button", { name: "Run Query" }).click();
			const countCell = page.locator("main table tbody tr td").first();
			await expect(countCell).toHaveText(/^\d+$/, { timeout: 15_000 });
			const rowCount = Number.parseInt(
				(await countCell.innerText()).trim(),
				10,
			);
			expect(Number.isFinite(rowCount) && rowCount > 0).toBe(true);
			await assertCleanLayout(page, "Live Step 7");

			// RunExplorerPage verification
			await page.getByRole("link", { name: "Runs", exact: true }).click();
			await expect(page.locator("#run-tab-payload")).toBeVisible();
			await expect
				.poll(
					async () =>
						page.locator("main select").first().locator("option").count(),
					{ timeout: 10_000 },
				)
				.toBeGreaterThanOrEqual(2);
			await assertCleanLayout(page, "Live RunExplorer");

			const shotDir = process.env.OPENDV_SCREENSHOT_DIR;
			if (shotDir) {
				mkdirSync(shotDir, { recursive: true });
				await page.screenshot({
					path: join(shotDir, "10_live_smoke_run_explorer.png"),
					fullPage: false,
				});
			}

			expect(
				consoleErrors,
				`console.error: ${consoleErrors.join("; ")}`,
			).toEqual([]);
			expect(pageErrors, `pageerror: ${pageErrors.join("; ")}`).toEqual([]);
			expect(
				badResponses,
				`HTTP >=400: ${JSON.stringify(badResponses)}`,
			).toEqual([]);
			console.log(
				`UAT-V27-LIVE-01 PASSED (provider=${PROVIDER}, step4=${run4.run_id}, step6=${run6.run_id}, table=raw_vault.${firstHub}, rows=${rowCount})`,
			);
		} catch (innerErr) {
			console.error(
				"Live smoke last <main> snapshot:\n",
				await page
					.locator("main")
					.innerText()
					.catch(() => ""),
			);
			throw innerErr;
		}
	} catch (err) {
		console.error("Live smoke server logs:\n", serverLogs.join(""));
		console.error("Live smoke consoleErrors:", consoleErrors);
		console.error("Live smoke badResponses:", badResponses);
		throw err;
	} finally {
		await browser.close();
		await killChild(proc);
		rmSync(liveTmp, { recursive: true, force: true });
		const hostAfter = snapshotDir(hostLocalOpendv);
		expect(
			hostAfter,
			"Host %LOCALAPPDATA%\\opendv must remain completely untouched",
		).toEqual(hostBefore);
	}
}

runLiveSmoke().catch((err) => {
	console.error(err);
	process.exit(1);
});

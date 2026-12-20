import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const CACHE_ROOT = join(REPO_ROOT, ".dev", "video-cache", "tutorials");
const RAW_VIDEO_DIR = join(CACHE_ROOT, "raw-web-tty");
const RAW_WEBM_OUT = join(CACHE_ROOT, "tut-09-web-tty-raw.webm");
const EVENTS_OUT = join(CACHE_ROOT, "tut-09-web-tty-events.json");

function parseArgs(argv) {
	const out = {
		port: 18765,
		agent: "claude",
		platform: process.platform === "win32" ? "win" : "posix",
		resume: null,
		part: null,
		prompt: null,
		cwdLabel: "olist-demo",
		resumeMode: null,
		prefix: "tut-09-v2",
		demoCwd: join(REPO_ROOT, ".dev", "odv-olist-demo-v2"),
		model: null,
	};
	for (let i = 0; i < argv.length; i += 1) {
		const arg = argv[i];
		if (arg === "--port" && argv[i + 1]) {
			out.port = Number(argv[i + 1]);
			i += 1;
		} else if (arg === "--agent" && argv[i + 1]) {
			out.agent = argv[i + 1];
			i += 1;
		} else if (arg === "--platform" && argv[i + 1]) {
			out.platform = argv[i + 1];
			i += 1;
		} else if (arg === "--resume" && argv[i + 1]) {
			out.resume = argv[i + 1];
			i += 1;
		} else if (arg === "--part" && argv[i + 1]) {
			out.part = Number(argv[i + 1]);
			i += 1;
		} else if (arg === "--prompt" && argv[i + 1]) {
			out.prompt = argv[i + 1];
			i += 1;
		} else if (arg === "--cwd-label" && argv[i + 1]) {
			out.cwdLabel = argv[i + 1];
			i += 1;
		} else if (arg === "--resume-mode" && argv[i + 1]) {
			out.resumeMode = argv[i + 1];
			i += 1;
		} else if (arg === "--prefix" && argv[i + 1]) {
			out.prefix = argv[i + 1];
			i += 1;
		} else if (arg === "--demo-cwd" && argv[i + 1]) {
			out.demoCwd = resolve(argv[i + 1]);
			i += 1;
		} else if (arg === "--model" && argv[i + 1]) {
			out.model = argv[i + 1];
			i += 1;
		}
	}
	return out;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function focusTerminal(page) {
	await page.click("#terminal-wrap");
	await page.evaluate(() => {
		const ta = document.querySelector(".xterm-helper-textarea");
		if (ta instanceof HTMLElement) ta.focus();
	});
}

async function typeLossless(page, text, delayMs = 20) {
	await focusTerminal(page);
	for (const ch of text) {
		await page.evaluate((c) => window.__sendRaw(c), ch);
		if (delayMs > 0) {
			await sleep(delayMs);
		}
	}
}

async function pressEnterLossless(page) {
	await page.evaluate(() => window.__sendRaw("\r"));
}

async function waitForVisibleMatch(page, predicateFn, timeoutMs = 30000, pollMs = 250) {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		const state = await page.evaluate(() => ({
			visible: window.__getVisibleText(),
			full: window.__getTerminalText(),
			lastWriteMs: window.__getLastWriteMs(),
			nowMs: performance.now(),
		}));
		if (predicateFn(state)) {
			return state;
		}
		await sleep(pollMs);
	}
	const snap = await page.evaluate(() => window.__getVisibleText());
	throw new Error(
		`Timed out after ${timeoutMs}ms waiting for terminal condition.\nVisible tail:\n${snap.slice(-1500)}`,
	);
}

async function waitForShellPrompt(page, promptMarker, minQuietMs = 600, timeoutMs = 45000) {
	await waitForVisibleMatch(
		page,
		(s) => {
			const tail = s.visible.trimEnd();
			const quiet = s.nowMs - s.lastWriteMs >= minQuietMs;
			return quiet && tail.endsWith(promptMarker);
		},
		timeoutMs,
		200,
	);
}

async function waitForAgentReady(page, agent, timeoutMs = 60000) {
	const deadline = Date.now() + timeoutMs;
	let dismissedTrust = false;
	let dismissedRenderer = false;
	while (Date.now() < deadline) {
		const state = await page.evaluate(() => ({
			visible: window.__getVisibleText(),
			lastWriteMs: window.__getLastWriteMs(),
			nowMs: performance.now(),
		}));
		const vis = state.visible;
		if (!dismissedTrust && agent === "agy" && vis.includes("Do you trust the contents of this project?")) {
			// agy defaults selection to "Yes, I trust this folder" (top item)
			await page.evaluate(() => window.__sendRaw("\r"));
			dismissedTrust = true;
			await sleep(1500);
			continue;
		}
		if (!dismissedTrust && agent !== "agy" && vis.includes("trust this folder")) {
			await page.evaluate(() => window.__sendRaw("\x1b[B"));
			await sleep(250);
			await page.evaluate(() => window.__sendRaw("\r"));
			dismissedTrust = true;
			await sleep(1200);
			continue;
		}
		if (!dismissedRenderer && vis.includes("fullscreen renderer")) {
			await page.evaluate(() => window.__sendRaw("\x1b[B"));
			await sleep(250);
			await page.evaluate(() => window.__sendRaw("\r"));
			dismissedRenderer = true;
			await sleep(1200);
			continue;
		}
		const quiet = state.nowMs - state.lastWriteMs >= 1400;
		const lines = vis
			.split("\n")
			.map((l) => l.trimEnd())
			.filter((l) => l.trim().length > 0);
		const tail = lines.slice(-10).join("\n");
		if (agent === "claude") {
			if (
				quiet &&
				!tail.includes("esc to interrupt") &&
				!tail.includes("trust this folder") &&
				!tail.includes("fullscreen renderer") &&
				(/[❯>]\s/.test(tail) || tail.includes("Claude Code"))
			) {
				if (lines.some((l) => l.includes("❯") || l.trimStart().startsWith(">"))) {
					return state;
				}
			}
		} else if (agent === "agy") {
			if (
				quiet &&
				!tail.includes("esc to cancel") &&
				!tail.includes("Do you trust the contents of this project?") &&
				!tail.includes("Choose your color scheme") &&
				!tail.includes("Terms of Service & Data Use") &&
				!tail.includes("Signing in") &&
				(tail.includes("? for shortcuts") ||
					(tail.includes("Antigravity CLI") && lines.some((l) => /^\s*>/.test(l))))
			) {
				return state;
			}
		} else if (quiet && lines.length > 0 && !tail.includes("Signing in")) {
			return state;
		}
		await sleep(300);
	}
	const snap = await page.evaluate(() => window.__getVisibleText());
	throw new Error(`Timed out waiting for ${agent} ready prompt.\nVisible:\n${snap.slice(-1500)}`);
}

async function waitForAgentTurnDone(
	page,
	baselineFullLen,
	{ minWaitMs = 6000, quietMs = 6500, timeoutMs = 600000, agent = "claude" } = {},
) {
	const startedAt = Date.now();
	const deadline = startedAt + timeoutMs;
	let sawBusy = false;
	let retriedEnter = false;

	while (Date.now() < deadline) {
		const elapsed = Date.now() - startedAt;
		const state = await page.evaluate(() => ({
			visible: window.__getVisibleText(),
			fullLen: window.__getTerminalText().length,
			lastWriteMs: window.__getLastWriteMs(),
			nowMs: performance.now(),
		}));

		const lines = state.visible
			.split("\n")
			.map((l) => l.trimEnd())
			.filter((l) => l.trim().length > 0);
		const bottom14 = lines.slice(-14).join("\n");
		const bottom8 = lines.slice(-8).join("\n");

		const isBusyNow =
			/esc to interrupt|esc to cancel|ctrl\+c to interrupt|ctrl\+b to run in background/i.test(bottom14) ||
			/[✶✻✽✳\u2800-\u28FF]/.test(bottom14) ||
			bottom14.includes("● ") ||
			/Running\s+…|\.\.\.\s*\(\d+[ms]/i.test(bottom14);

		if (isBusyNow || state.fullLen > baselineFullLen + 80) {
			sawBusy = true;
		}

		if (!sawBusy && !retriedEnter && elapsed >= 3500) {
			await pressEnterLossless(page);
			retriedEnter = true;
			await sleep(500);
			continue;
		}

		if (sawBusy && elapsed >= minWaitMs) {
			const quietFor = state.nowMs - state.lastWriteMs;
			const hasActiveSpinner = lines
				.slice(-14)
				.some(
					(l) =>
						/^[✶✻✽✳\u2800-\u28FF]/.test(l.trimStart()) &&
						!/·\s*done\b/i.test(l) &&
						/(?:…|\.{3}|\(\d+[ms]|Generating|Thinking|Running|Working)/i.test(l),
				);
			const bottom4 = lines.slice(-4).join("\n");
			const bottom6 = lines.slice(-6).join("\n");
			const stillBusy =
				/esc to interrupt|esc to cancel|ctrl\+c to interrupt|ctrl\+b to run in background|Enter to select|shells? still running|Running in the background/i.test(
					bottom14,
				) ||
				hasActiveSpinner ||
				/\bBash\([^)]*\)\s*$/.test(bottom8) ||
				(agent === "agy" &&
					(/\b\d+\s+task\(s\)\s*·\s*\/tasks/i.test(bottom4) ||
						/●\s*\[\d{2}:\d{2}:\d{2}\].*\brunning\b/i.test(bottom6)));
			const hasPrompt =
				agent === "agy"
					? bottom4.includes("? for shortcuts") && lines.slice(-8).some((l) => /^\s*>(?:\s|$)/.test(l))
					: lines.slice(-8).some((l) => /^\s*[❯>](?:\s|$)/.test(l) || l.includes("❯"));

			if (!stillBusy && hasPrompt && quietFor >= quietMs) {
				return {
					elapsedMs: elapsed,
					fullLen: state.fullLen,
					visible: state.visible,
					tail: bottom8,
				};
			}
		}
		await sleep(500);
	}

	const snap = await page.evaluate(() => window.__getVisibleText());
	throw new Error(
		`Timed out after ${timeoutMs}ms waiting for agent turn completion.\nVisible tail:\n${snap.slice(-1800)}`,
	);
}

async function main() {
	const args = parseArgs(process.argv.slice(2));
	const isResume = Boolean(args.resume);
	const partNum = isResume ? (args.part ?? 2) : 1;
	const prefix = args.prefix || "tut-09-v2";
	const videoDir = isResume
		? join(CACHE_ROOT, `raw-${prefix}-part${partNum}`)
		: join(CACHE_ROOT, `raw-${prefix}`);
	const webmOut = isResume
		? join(CACHE_ROOT, `${prefix}-part${partNum}-raw.webm`)
		: join(CACHE_ROOT, `${prefix}-raw.webm`);
	const eventsOut = isResume
		? join(CACHE_ROOT, `${prefix}-part${partNum}-events.json`)
		: join(CACHE_ROOT, `${prefix}-events.json`);

	mkdirSync(CACHE_ROOT, { recursive: true });
	if (existsSync(videoDir)) {
		rmSync(videoDir, { recursive: true, force: true });
	}
	mkdirSync(videoDir, { recursive: true });

	const promptMarker = args.platform === "win" ? `${args.cwdLabel}>` : `${args.cwdLabel}$`;
	const events = {
		agent: args.agent,
		platform: args.platform,
		resumeSessionId: args.resume,
		url: `http://127.0.0.1:${args.port}/`,
		startedAtIso: new Date().toISOString(),
		beats: [],
	};

	const browser = await chromium.launch({ headless: true });
	const context = await browser.newContext({
		viewport: { width: 1920, height: 1080 },
		deviceScaleFactor: 1,
		recordVideo: {
			dir: videoDir,
			size: { width: 1920, height: 1080 },
		},
	});

	const page = await context.newPage();
	const t0 = Date.now();
	const nowSec = () => Number(((Date.now() - t0) / 1000).toFixed(3));

	const probeState = () => {
		const out = execFileSync(
			"uv",
			[
				"run",
				"--project",
				REPO_ROOT,
				"python",
				join(REPO_ROOT, "scripts", "video", "_probe_olist_state.py"),
				"--cwd",
				args.demoCwd,
				"--project",
				"olist_commerce",
			],
			{ cwd: REPO_ROOT, encoding: "utf-8", stdio: ["ignore", "pipe", "pipe"] },
		);
		return JSON.parse(out.trim());
	};

	const saveEvents = () => {
		writeFileSync(eventsOut, JSON.stringify(events, null, 2), "utf-8");
	};

	try {
		await page.goto(events.url, { waitUntil: "domcontentloaded" });
		await page.waitForFunction(() => window.__ready === true, null, { timeout: 30000 });
		await sleep(800);

		// Pre-beat setup: clean short shell prompt and clear screen before typing.
		const setupCmd =
			args.platform === "win"
				? `function prompt { "${args.cwdLabel}> " }; Clear-Host`
				: `export PS1="${args.cwdLabel}$ "; clear`;
		await page.evaluate((cmd) => window.__sendRaw(`${cmd}\r`), setupCmd);
		await waitForShellPrompt(page, promptMarker, 800, 20000);
		await sleep(1200);

		async function runAgentTurn(beatId, label, promptText, opts = {}) {
			const beatStart = nowSec();
			const baselineLen = await page.evaluate(() => window.__getTerminalText().length);
			const typingStart = nowSec();
			await typeLossless(page, promptText, 18);
			await sleep(300);
			const enterPressed = nowSec();
			await pressEnterLossless(page);
			const res = await waitForAgentTurnDone(page, baselineLen, { ...opts, agent: args.agent });
			const responseComplete = nowSec();
			await sleep(opts.holdAfterMs ?? 2800);
			const beatEnd = nowSec();
			events.beats.push({
				id: beatId,
				kind: "agent",
				label,
				prompt: promptText,
				beatStartSec: beatStart,
				typingStartSec: typingStart,
				enterPressedSec: enterPressed,
				responseCompleteSec: responseComplete,
				beatEndSec: beatEnd,
				visibleTail: res.visible.slice(-4000),
			});
			saveEvents();
			console.log(`[${beatId}] done (${beatStart}s -> ${beatEnd}s)`, { flush: true });
			return res.visible;
		}

	if (isResume) {
		const sysRule =
			"CRITICAL: Run every opendv CLI command synchronously in the foreground (never run commands in background shells, and do not start background opendv serve servers). Wait for each command to finish before replying.";
		const agyModelFlag = args.model ? ` --model ${args.model}` : "";
		const resumeCmd =
			args.agent === "agy"
				? `agy --resume ${args.resume}${agyModelFlag} --dangerously-skip-permissions`
				: `claude --resume ${args.resume} --allowedTools "Bash,Read,Write,Edit,Glob,Grep" --disallowedTools "AskUserQuestion" --append-system-prompt "${sysRule}"`;
		await page.evaluate((cmd) => window.__sendRaw(`${cmd}\r`), resumeCmd);
		await waitForAgentReady(page, args.agent, 60000);
		await sleep(1500);
		events.resumeReadySec = nowSec();

		const resMode = args.resumeMode ?? "olist-part2";
		if (resMode === "olist-part2") {
			// Beat 5: Acknowledge approved redrafted glossary & run Stage 2 grounding synchronously
			const b5Vis = await runAgentTurn(
				"beat-5-ground-and-coverage",
				"Verify Approved Redraft & Complete Stage 2 Grounding",
				"Nice — I checked the redrafted glossary (fc481327): customer_unique_id is the durable key, checkout_customer holds customer_id, order_payment uses (order_id, payment_sequential), and order_item uses (order_id, order_item_id). Show a quick summary of those fixes, then run ontology construct synchronously in the foreground using the active glossary (pause on any clarification hold), and show me the concepts and column coverage.",
				{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
			);

			if (/HOLD_CHECKPOINTED|clarification hold|paused for your|q-/i.test(b5Vis.slice(-2600))) {
				await runAgentTurn(
					"beat-5b-resolve-ontology-hold",
					"Resolve Stage 2 Clarification Hold & Check Coverage",
					"Good catch — let's go with your recommended options on those open holds, resume grounding synchronously in the foreground, and show me the final concept list and 100% column coverage.",
					{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
				);
			}

			// Beat 6: Commit Graph A & run Stage 3 Data Vault build synchronously
			const b6Vis = await runAgentTurn(
				"beat-6-commit-and-vault-build",
				"Commit Graph A & Build Data Vault 2.0 Model",
				"Coverage looks solid — commit the concepts if not committed yet, then run vault build synchronously in the foreground using balanced policy (pause if there are any hard-to-undo modeling decisions I should weigh in on).",
				{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
			);

			if (/HOLD_CHECKPOINTED|Steward Interrupt|Horizon|paused for your|V7-Q-|HQ-/i.test(b6Vis.slice(-2600))) {
				await runAgentTurn(
					"beat-6b-resolve-vault-holds",
					"Resolve Vault Steward Interrupts & Certify",
					"Those recommendations sound solid — apply them synchronously in the foreground and finish certifying the Data Vault model.",
					{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
				);
			}

			// Beat 7: Deep modeler review & Q&A on entity map, 6-pillar scorecard, constraints, split payments, line items & privacy
			await runAgentTurn(
				"beat-7-model-review-qa",
				"Review Blueprint, 6-Pillar Score & Design Q&A",
				"Let's review what Open-DV built. Show me the ASCII entity map, 6-pillar quality scorecard, and lock-in constraints — and explain why order_payments and order_items were modeled the way they were, plus how customer location privacy is handled.",
				{ minWaitMs: 8000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 3500 },
			);

			// Beat 8: Compile DuckDB & dbt, migrate locally, run 5-row live query peek
			await runAgentTurn(
				"beat-8-compile-query-verify",
				"Compile DuckDB/dbt, Migrate & Query Live Rows",
				"This looks clean and well-reasoned. Compile the DuckDB SQL and dbt project, load our Olist data into local DuckDB, and run a 5-row query on one of the ready-to-query views so I can verify the live output before we seal Wave 1.",
				{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 4500 },
			);
		} else if (resMode === "olist-part3") {
			// Beat 9: Apply Option A concept fixes, validate & show diff
			await runAgentTurn(
				"beat-9-fix-concepts-diff",
				"Apply Option A Concept Fixes & Review Diff",
				"Yes — go ahead with Option A. Fix the concepts (Product keyed on product_id only with category as a lookup, Customer key scope on customer_unique_id, remove the duplicate order-line concept and leftover relationships, fix the lookup tables, and set seller zip back to non-PII), validate, and show me the diff before committing 0.2.0.",
				{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 3000 },
			);

			// Beat 10: Commit 0.2.0 & rebuild Data Vault 2.0 synchronously until certified
			const b10Vis = await runAgentTurn(
				"beat-10-commit-rebuild-certify",
				"Commit ont-0.2.0 & Certify Data Vault 2.0",
				"That diff looks spot-on. Commit ont-0.2.0, then rebuild the Data Vault 2.0 model synchronously in the foreground using balanced settings. If any minor hold pauses, apply your recommended choice so we finish certifying cleanly.",
				{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
			);

			if (/HOLD_CHECKPOINTED|Steward Interrupt|Horizon|paused for your|V7-Q-|HQ-/i.test(b10Vis.slice(-2600))) {
				await runAgentTurn(
					"beat-10b-resolve-holds-certify",
					"Resolve Final Vault Holds & Certify",
					"Apply those recommended choices synchronously in the foreground and finish certifying the Data Vault model.",
					{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
				);
			}

			// Beat 11: Real scorecard, ASCII entity map, lock-in constraints, DuckDB/dbt compile, migrate & 5-row live query peek
			await runAgentTurn(
				"beat-11-certified-review-query",
				"Certified Blueprint, Scorecard & Live DuckDB Query",
				"Now show me the certified ASCII entity map, 6-pillar quality scorecard, and lock-in constraints — then compile DuckDB SQL and dbt, run storage migrate for duckdb_local, and run a 5-row query on one of the ready-to-query information_mart views so we can verify real Olist rows.",
				{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 600000, holdAfterMs: 5000 },
			);
		} else if (resMode === "agy-finish") {
			let lastVis = await page.evaluate(() => window.__getVisibleText());
			const askedKeys = new Set();
			let reviewedVault = false;
			let queriedDuckDb = false;

			for (let turn = 1; turn <= 8; turn += 1) {
				const st = probeState();
				console.log(`[agy-finish turn=${turn}] ${JSON.stringify(st)}`);
				const s6 = st.latest_step6;

				if (!st.active_vault_ir_rev_id) {
					const holdKey = s6 ? `${s6.run_id}:${s6.last_seq}` : `turn:${turn}`;
					if (!askedKeys.has(holdKey)) {
						askedKeys.add(holdKey);
						lastVis = await runAgentTurn(
							`beat-11a-ask-horizon-${askedKeys.size}`,
							"Ask Trade-Offs on Horizon Wave-2 Assumptions",
							"What's the trade-off on those 3 Horizon choices before I accept?",
							{ minWaitMs: 6000, quietMs: 7500, timeoutMs: 300000, holdAfterMs: 3200 },
						);
					} else {
						lastVis = await runAgentTurn(
							`beat-11b-accept-horizon-${askedKeys.size}`,
							"Accept Horizon Assumptions & Certify Wave 1",
							"Makes sense — accept those recommendations and finish certifying Wave 1.",
							{ minWaitMs: 12000, quietMs: 8500, timeoutMs: 900000, holdAfterMs: 3500 },
						);
					}
					continue;
				}

				if (!reviewedVault) {
					reviewedVault = true;
					lastVis = await runAgentTurn(
						"beat-12-review-vault-outputs",
						"Review Entity Map, 6-Pillar Scorecard & Rationale",
						"Show the entity map, 6-pillar scorecard, and constraints. Why model payments and privacy that way?",
						{ minWaitMs: 8000, quietMs: 7500, timeoutMs: 420000, holdAfterMs: 4500 },
					);
					continue;
				}
				if (!queriedDuckDb) {
					queriedDuckDb = true;
					lastVis = await runAgentTurn(
						"beat-13-compile-and-query",
						"Review Waivers, Compile DuckDB/dbt, Migrate & Query 5 Rows",
						"Any open waivers to review? Then compile DuckDB and dbt, migrate to duckdb_local, and query 5 live rows.",
						{ minWaitMs: 10000, quietMs: 8500, timeoutMs: 600000, holdAfterMs: 5000 },
					);
					break;
				}
			}
		} else if (resMode === "v2-finish") {
			let lastVis = await page.evaluate(() => window.__getVisibleText());
			let startedFreshBuild = false;
			const askedS3HoldKeys = new Set();
			let reviewedVault = false;
			let queriedDuckDb = false;

			for (let turn = 1; turn <= 6; turn += 1) {
				const st = probeState();
				console.log(`[v2-finish turn=${turn}] ${JSON.stringify(st)}`);
				const tail = lastVis.slice(-3000);
				const s6 = st.latest_step6;

				if (!st.active_vault_ir_rev_id) {
					if (!startedFreshBuild) {
						startedFreshBuild = true;
						lastVis = await runAgentTurn(
							"beat-11-certify-vault",
							"Run Fresh Balanced Build & Certify Vault",
							"That stalled run cleared — run a fresh balanced build to finish certifying, pausing on any holds.",
							{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 1200000, holdAfterMs: 3200 },
						);
					} else if (
						s6 &&
						(s6.status === "BUDGET_EXCEEDED" ||
							/BUDGET_EXCEEDED|token cap|exceeded.*cap|out of budget/i.test(tail))
					) {
						lastVis = await runAgentTurn(
							`beat-11-raise-budget-${turn}`,
							"Raise Budget Cap & Resume Build",
							"Raise the budget cap and resume.",
							{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 1200000, holdAfterMs: 3200 },
						);
					} else {
						const holdKey = s6 ? `${s6.run_id}:${s6.last_seq}` : `turn:${turn}`;
						if (!askedS3HoldKeys.has(holdKey)) {
							askedS3HoldKeys.add(holdKey);
							lastVis = await runAgentTurn(
								"beat-11a-ask-hold",
								"Ask Trade-Offs on Final Vault Choices",
								"What's the trade-off on those choices before I pick?",
								{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 300000, holdAfterMs: 3200 },
							);
						} else {
							lastVis = await runAgentTurn(
								"beat-11b-resolve-hold",
								"Apply Recommendations & Finish Certifying",
								"Makes sense — go with your recommendations and finish certifying.",
								{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 1200000, holdAfterMs: 3200 },
							);
						}
					}
					continue;
				}

				if (!reviewedVault) {
					reviewedVault = true;
					lastVis = await runAgentTurn(
						"beat-12-review-vault-outputs",
						"Review Entity Map, 6-Pillar Scorecard & Rationale",
						"Show the entity map, 6-pillar scorecard, and constraints. Why model payments and privacy that way?",
						{ minWaitMs: 8000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 4500 },
					);
					continue;
				}
				if (!queriedDuckDb) {
					queriedDuckDb = true;
					lastVis = await runAgentTurn(
						"beat-13-compile-and-query",
						"Review Waivers, Compile DuckDB/dbt & Query 5 Live Rows",
						"Any open waivers to review? Then compile DuckDB and dbt and query 5 live rows.",
						{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 600000, holdAfterMs: 5000 },
					);
					break;
				}
			}
		} else {
			const beatId = `beat-resume-part${partNum}`;
			await runAgentTurn(
				beatId,
				`Resumed Co-Pilot Session Part ${partNum}`,
				args.prompt ??
					"Let's pick up where we left off. Finish verifying the Olist Data Vault model, show me the entity map, 6-pillar scorecard, and lock-in constraints, then compile and migrate to local DuckDB and run a 5-row query on one of the ready-to-query views.",
				{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 4500 },
			);
		}
	} else {
		// Beat 1: Live shell check of bundled skills, export into target agent, inspect real Olist data & launch agent
		const beat1Start = nowSec();
		const exportCmd =
			args.agent === "agy"
				? "opendv skills export --target agents --force"
				: "opendv skills export --target claude --force";
		const shellCmds =
			args.platform === "win"
				? [
						"opendv skills list",
						exportCmd,
						"Get-ChildItem data | Select-Object Name, Length",
					]
				: [
						"opendv skills list",
						exportCmd,
						"ls -lh data",
					];

		for (const cmd of shellCmds) {
			await typeLossless(page, cmd, 24);
			await sleep(200);
			await pressEnterLossless(page);
			await sleep(350);
			await waitForShellPrompt(page, promptMarker, 900, 60000);
			await sleep(900);
		}

		const agyLaunchModelFlag = args.model ? ` --model ${args.model}` : "";
		const agentLaunchCmd =
			args.agent === "agy"
				? `agy${agyLaunchModelFlag} --dangerously-skip-permissions`
				: 'claude --allowedTools "Bash,Read,Write,Edit,Glob,Grep" --disallowedTools "AskUserQuestion"';
		await typeLossless(page, agentLaunchCmd, 22);
		await sleep(200);
		const launchEnterSec = nowSec();
		await pressEnterLossless(page);
		await waitForAgentReady(page, args.agent, 60000);
		const launchReadySec = nowSec();
		await sleep(1500);
		events.beats.push({
			id: "beat-1-setup-launch",
			kind: "shell_and_launch",
			label:
				args.agent === "agy"
					? "Export Skills, Inspect Olist CC0 Files & Launch Antigravity (Helium)"
					: "Export Skills, Inspect Olist CC0 Files & Launch Claude Code",
			beatStartSec: beat1Start,
			typingStartSec: beat1Start,
			enterPressedSec: launchEnterSec,
			responseCompleteSec: launchReadySec,
			beatEndSec: nowSec(),
		});
		console.log(`[beat-1-setup-launch] done (${beat1Start}s -> ${nowSec()}s)`);

		// Beat 2: Short natural kickoff — ask where to start
		await runAgentTurn(
			"beat-2-kickoff",
			"Natural Kickoff & Asking Where to Start",
			"Hey, I put some Olist CSVs and notes in ./data. Where do we start?",
			{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 240000, holdAfterMs: 3000 },
		);

		// Beat 3: Initialize project with guided defaults & profile ./data
		await runAgentTurn(
			"beat-3-init-and-profile",
			"Create Project & Profile Olist Sources",
			"Call it olist_commerce, use arbitrary with guided defaults, and profile ./data. Anything tricky?",
			{ minWaitMs: 8000, quietMs: 6500, timeoutMs: 360000, holdAfterMs: 3200 },
		);

		// Beat 4: Run Stage 2 concept discovery and pause at draft glossary
		await runAgentTurn(
			"beat-4-discover-glossary",
			"Run Concept Discovery & Pause at Draft Glossary",
			"Good catch on customer_id. Run concept discovery and pause at the draft glossary.",
			{ minWaitMs: 12000, quietMs: 8500, timeoutMs: 1200000, holdAfterMs: 3000 },
		);

		// State-driven adaptive short-prompt loop backed by _probe_olist_state.py
		let lastVis = await page.evaluate(() => window.__getVisibleText());
		let glossaryInspectCount = 0;
		let glossaryRedraftCount = 0;
		const inspectedDraftShas = new Set();
		const askedS2HoldKeys = new Set();
		const askedS3HoldKeys = new Set();
		let reviewedConcepts = false;
		let fixedConcepts = false;
		let reviewedVault = false;
		let queriedDuckDb = false;

		for (let turn = 1; turn <= 18; turn += 1) {
			const st = probeState();
			console.log(`[probe turn=${turn}] ${JSON.stringify(st)}`);
			const tail = lastVis.slice(-3000);
			const s4 = st.latest_step4;
			const s6 = st.latest_step6;

			if (st.glossary_draft_status === "PENDING_STEWARD_APPROVAL") {
				const sha = st.glossary_draft_sha ?? "unknown";
				if (!inspectedDraftShas.has(sha) && glossaryInspectCount === 0) {
					inspectedDraftShas.add(sha);
					glossaryInspectCount += 1;
					lastVis = await runAgentTurn(
						"beat-5-inspect-glossary",
						"Inspect Draft Glossary vs. Governance Notes",
						"Show me the draft glossary first. Does it match our notes, or is anything off?",
						{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 300000, holdAfterMs: 3500 },
					);
				} else if (
					glossaryRedraftCount === 0 &&
					/redraft|reject|option a|mismatch|issue|missing|incorrect|wrong|bug|should fix|composite|doesn't match|does not match|trap/i.test(
						tail,
					)
				) {
					glossaryRedraftCount += 1;
					lastVis = await runAgentTurn(
						"beat-6-redraft-glossary",
						"Redraft Glossary With Recommended Fixes",
						"Good catch — redraft with your recommended fixes and pause again.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
					);
				} else {
					lastVis = await runAgentTurn(
						glossaryRedraftCount > 0 ? "beat-6b-approve-glossary" : "beat-6-approve-glossary",
						"Approve Glossary & Finish Grounding",
						"Looks good enough — approve this glossary and finish grounding, pausing on any holds.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3200 },
					);
				}
				continue;
			}

			if (s4 && ["HOLD_CHECKPOINTED", "PAUSED", "BUDGET_EXCEEDED"].includes(s4.status)) {
				const holdKey = `${s4.run_id}:${s4.last_seq}`;
				if (
					s4.status === "BUDGET_EXCEEDED" ||
					/BUDGET_EXCEEDED|token cap|exceeded.*cap|out of budget/i.test(tail)
				) {
					lastVis = await runAgentTurn(
						`beat-7-raise-s2-budget-${turn}`,
						"Raise Stage 2 Token Budget & Resume",
						"Raise the token budget cap and resume.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
					);
				} else if (!askedS2HoldKeys.has(holdKey)) {
					askedS2HoldKeys.add(holdKey);
					lastVis = await runAgentTurn(
						`beat-7a-ask-s2-tradeoff-${askedS2HoldKeys.size}`,
						"Ask Trade-Offs on Stage 2 Holds",
						"What's the trade-off on those holds before I decide?",
						{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 300000, holdAfterMs: 3200 },
					);
				} else {
					lastVis = await runAgentTurn(
						`beat-7b-resolve-s2-hold-${askedS2HoldKeys.size}`,
						"Resolve Stage 2 Holds & Finish Grounding",
						"Makes sense — go with your recommended keys and finish grounding.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3200 },
					);
				}
				continue;
			}

			if (s4 && s4.status === "COMPLETED" && !st.ontology_committed) {
				if (!reviewedConcepts) {
					reviewedConcepts = true;
					lastVis = await runAgentTurn(
						"beat-8-review-concepts",
						"Review Concepts & Column Coverage",
						"Show me the concepts and column coverage. Anything look off before we commit?",
						{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 360000, holdAfterMs: 3800 },
					);
				} else if (
					!fixedConcepts &&
					/duplicate|mismatch|wrong|bug|fix|should update|recommend.*fix|option a|scope|bundl|non-pii|pii flag/i.test(
						tail,
					) &&
					!/nothing.*wrong|looks clean|ready to commit|no issues/i.test(lastVis.slice(-1500))
				) {
					fixedConcepts = true;
					lastVis = await runAgentTurn(
						"beat-8b-fix-concepts",
						"Apply Concept Fixes & Show Diff",
						"Good eye — apply those fixes and show the diff.",
						{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 3200 },
					);
				} else {
					lastVis = await runAgentTurn(
						"beat-9-commit-and-build",
						"Commit Ontology & Run Balanced Vault Build",
						"Looks solid. Commit the ontology and run a balanced Data Vault build.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3200 },
					);
				}
				continue;
			}

			if (st.ontology_committed && !st.active_vault_ir_rev_id) {
				if (!s6) {
					lastVis = await runAgentTurn(
						"beat-9b-start-vault-build",
						"Start Balanced Data Vault Build",
						"Run a balanced Data Vault build and pause on any big decisions.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3200 },
					);
				} else if (
					s6.status === "BUDGET_EXCEEDED" ||
					/BUDGET_EXCEEDED|token cap|exceeded.*cap|out of budget/i.test(tail)
				) {
					lastVis = await runAgentTurn(
						`beat-10-raise-s3-budget-${turn}`,
						"Raise Stage 3 Budget Cap & Resume",
						"Raise the budget cap and resume the build.",
						{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3000 },
					);
				} else {
					const holdKey = `${s6.run_id}:${s6.last_seq}`;
					if (!askedS3HoldKeys.has(holdKey)) {
						askedS3HoldKeys.add(holdKey);
						lastVis = await runAgentTurn(
							`beat-10a-ask-s3-tradeoff-${askedS3HoldKeys.size}`,
							"Ask Trade-Off & Rationale on Vault Hold",
							"What's the trade-off on that hold? Why do you recommend that option?",
							{ minWaitMs: 6000, quietMs: 6500, timeoutMs: 300000, holdAfterMs: 3200 },
						);
					} else {
						lastVis = await runAgentTurn(
							`beat-10b-resolve-s3-hold-${askedS3HoldKeys.size}`,
							"Record Decision & Certify Data Vault",
							"Makes sense — record that decision and finish certifying the vault.",
							{ minWaitMs: 12000, quietMs: 6500, timeoutMs: 900000, holdAfterMs: 3200 },
						);
					}
				}
				continue;
			}

			if (st.active_vault_ir_rev_id) {
				if (!reviewedVault) {
					reviewedVault = true;
					lastVis = await runAgentTurn(
						"beat-11-review-vault-outputs",
						"Review Entity Map, 6-Pillar Scorecard & Rationale",
						"Show the entity map, 6-pillar scorecard, and constraints. Why model payments and privacy that way?",
						{ minWaitMs: 8000, quietMs: 6500, timeoutMs: 420000, holdAfterMs: 4500 },
					);
					continue;
				}
				if (!queriedDuckDb) {
					queriedDuckDb = true;
					lastVis = await runAgentTurn(
						"beat-12-compile-and-query",
						"Review Waivers, Compile DuckDB/dbt & Query 5 Live Rows",
						"Any open waivers to review? Otherwise compile DuckDB and dbt and query 5 live rows.",
						{ minWaitMs: 10000, quietMs: 6500, timeoutMs: 600000, holdAfterMs: 5000 },
					);
					break;
				}
			}

			console.log(`[probe turn=${turn}] unhandled state; stopping loop safely.`);
			break;
		}
	}

		events.finalVisibleText = await page.evaluate(() => window.__getVisibleText());
		events.totalDurationSec = nowSec();
	} finally {
		try {
			await page.close();
		} catch {}
		try {
			await context.close();
		} catch {}
		try {
			await browser.close();
		} catch {}

		const files = existsSync(videoDir) ? readdirSync(videoDir).filter((f) => f.endsWith(".webm")) : [];
		if (files.length > 0) {
			const recordedWebm = join(videoDir, files[0]);
			copyFileSync(recordedWebm, webmOut);
			events.rawWebmPath = webmOut;
			console.log(`Saved raw Web-TTY recording: ${webmOut}`);
		}
		events.totalDurationSec = events.totalDurationSec ?? nowSec();
		saveEvents();
		console.log(`Saved timeline events: ${eventsOut}`);
	}
}

main().catch((err) => {
	console.error(err);
	process.exit(1);
});

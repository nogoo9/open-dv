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

async function typeLossless(page, text, delayMs = 22) {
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
	throw new Error(`Timed out after ${timeoutMs}ms waiting for terminal condition.\nVisible tail:\n${snap.slice(-1500)}`);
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

async function waitForAgentReady(page, agent, timeoutMs = 45000) {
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
		if (!dismissedTrust && vis.includes("trust this folder")) {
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
		const quiet = state.nowMs - state.lastWriteMs >= 1200;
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
	{ minWaitMs = 5000, quietMs = 5500, timeoutMs = 420000 } = {},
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
			/esc to interrupt|ctrl\+c to interrupt|ctrl\+b to run in background/i.test(bottom14) ||
			/[✶✻✽✳⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]/.test(bottom14) ||
			bottom14.includes("● ");

		if (isBusyNow || state.fullLen > baselineFullLen + 80) {
			sawBusy = true;
		}

		if (!sawBusy && !retriedEnter && elapsed >= 3000) {
			await pressEnterLossless(page);
			retriedEnter = true;
			await sleep(500);
			continue;
		}

		if (sawBusy && elapsed >= minWaitMs) {
			const quietFor = state.nowMs - state.lastWriteMs;
			const stillBusy =
				/esc to interrupt|ctrl\+c to interrupt|ctrl\+b to run in background|Enter to select|shells? still running|Running in the background/i.test(
					bottom14,
				) || /[✶✻✽✳⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏].*\(\d+[ms]/i.test(bottom14);
			const hasPrompt = lines
				.slice(-8)
				.some((l) => /^\s*[❯>](?:\s|$)/.test(l) || l.includes("❯"));

			if (!stillBusy && hasPrompt && quietFor >= quietMs) {
				return {
					elapsedMs: elapsed,
					fullLen: state.fullLen,
					tail: bottom8,
				};
			}
		}
		await sleep(500);
	}

	const snap = await page.evaluate(() => window.__getVisibleText());
	throw new Error(`Timed out after ${timeoutMs}ms waiting for agent turn completion.\nVisible tail:\n${snap.slice(-1800)}`);
}

async function main() {
	const args = parseArgs(process.argv.slice(2));
	const isResume = Boolean(args.resume);
	const partNum = isResume ? (args.part ?? 2) : 1;
	const videoDir = isResume ? join(CACHE_ROOT, `raw-web-tty-part${partNum}`) : RAW_VIDEO_DIR;
	const webmOut = isResume ? join(CACHE_ROOT, `tut-09-web-tty-part${partNum}-raw.webm`) : RAW_WEBM_OUT;
	const eventsOut = isResume ? join(CACHE_ROOT, `tut-09-web-tty-part${partNum}-events.json`) : EVENTS_OUT;

	mkdirSync(CACHE_ROOT, { recursive: true });
	if (existsSync(videoDir)) {
		rmSync(videoDir, { recursive: true, force: true });
	}
	mkdirSync(videoDir, { recursive: true });

	const promptMarker = args.platform === "win" ? "odv-demo>" : "odv-demo$";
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

	await page.goto(events.url, { waitUntil: "domcontentloaded" });
	await page.waitForFunction(() => window.__ready === true, null, { timeout: 30000 });
	await sleep(800);

	// Pre-beat setup: clean short shell prompt and clear screen before typing.
	const setupCmd =
		args.platform === "win"
			? 'function prompt { "odv-demo> " }; Clear-Host'
			: 'export PS1="odv-demo$ "; clear';
	await page.evaluate((cmd) => window.__sendRaw(`${cmd}\r`), setupCmd);
	await waitForShellPrompt(page, promptMarker, 800, 20000);
	await sleep(1200);

	async function runAgentTurn(beatId, label, promptText, opts = {}) {
		const beatStart = nowSec();
		const baselineLen = await page.evaluate(() => window.__getTerminalText().length);
		const typingStart = nowSec();
		await typeLossless(page, promptText, 22);
		await sleep(300);
		const enterPressed = nowSec();
		await pressEnterLossless(page);
		await waitForAgentTurnDone(page, baselineLen, opts);
		const responseComplete = nowSec();
		await sleep(opts.holdAfterMs ?? 2500);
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
		});
		console.log(`[${beatId}] done (${beatStart}s -> ${beatEnd}s)`);
	}

	if (isResume) {
		const resumeCmd =
			args.agent === "agy"
				? `agy --resume ${args.resume} --dangerously-skip-permissions`
				: `claude --resume ${args.resume} --allowedTools "Bash,Read,Write,Edit,Glob,Grep" --disallowedTools "AskUserQuestion"`;
		await page.evaluate((cmd) => window.__sendRaw(`${cmd}\r`), resumeCmd);
		await waitForAgentReady(page, args.agent, 45000);
		await sleep(1500);
		events.resumeReadySec = nowSec();

		const beatId = partNum === 3 ? "beat-8-certify-duckdb-peek" : `beat-part${partNum}`;
		const beatLabel =
			partNum === 3
				? "Answer HQ-01..HQ-04, Certify Vault & Query DuckDB Information Mart"
				: `Resumed Co-Pilot Session Part ${partNum}`;
		const defaultPrompt =
			"Graph A ont-0.1.1-aaa751c8 and active decision dec-15c795fb (single_six_way_link) are now saved. Run opendv vault build --project am_copilot --policy balanced --wait synchronously in the foreground (do not use background shells). Once certified, print concise Markdown tables for vault entities list, scorecard, and fragility, compile and migrate to duckdb_local, and run opendv storage query on a compiled information_mart view to peek at live rows.";
		await runAgentTurn(
			beatId,
			beatLabel,
			args.prompt ?? defaultPrompt,
			{ minWaitMs: 12000, quietMs: 6000, timeoutMs: 900000, holdAfterMs: 4500 },
		);
	} else {
		// Beat 1: Live shell skill check, export, demo files & launching agent CLI
		const beat1Start = nowSec();
		const shellCmds =
			args.platform === "win"
				? [
						"opendv --json skills list",
						"opendv skills export --target claude --force",
						"Get-ChildItem data | Select-Object Name, Length",
					]
				: [
						"opendv --json skills list",
						"opendv skills export --target claude --force",
						"ls -lh data",
					];

		for (const cmd of shellCmds) {
			await typeLossless(page, cmd, 26);
			await sleep(200);
			await pressEnterLossless(page);
			await sleep(350);
			await waitForShellPrompt(page, promptMarker, 900, 60000);
			await sleep(900);
		}

		const agentLaunchCmd =
			args.agent === "agy"
				? "agy --dangerously-skip-permissions"
				: 'claude --allowedTools "Bash,Read,Write,Edit,Glob,Grep" --disallowedTools "AskUserQuestion"';
		await typeLossless(page, agentLaunchCmd, 24);
		await sleep(200);
		const launchEnterSec = nowSec();
		await pressEnterLossless(page);
		await waitForAgentReady(page, args.agent, 45000);
		const launchReadySec = nowSec();
		await sleep(1500);
		events.beats.push({
			id: "beat-1-setup-launch",
			kind: "shell_and_launch",
			label: "Skill Export, Source Inspection & Launch Agent CLI",
			beatStartSec: beat1Start,
			typingStartSec: beat1Start,
			enterPressedSec: launchEnterSec,
			responseCompleteSec: launchReadySec,
			beatEndSec: nowSec(),
		});
		console.log(`[beat-1-setup-launch] done (${beat1Start}s -> ${nowSec()}s)`);

		// Beat 2: Preflight (opendv doctor --probe) & Mode Selection Checkpoint
		await runAgentTurn(
			"beat-2-preflight-mode",
			"Co-Pilot Preflight & Grounding Mode Checkpoint",
			"Use the opendv-copilot skill to guide me in modeling ./data into a Data Vault 2.0 warehouse. Run Step 0 preflight (opendv doctor --probe), briefly explain the 3 --domain-mode options, and pause to ask for my project ID, namespace, and mode.",
			{ minWaitMs: 6000, quietMs: 5500, timeoutMs: 240000, holdAfterMs: 2500 },
		);

		// Beat 3: Init FIBO Project, configure single-harness critics, attach 4 sources & show Catalog
		await runAgentTurn(
			"beat-3-project-sources",
			"Create FIBO Project, Attach Structured & Unstructured Sources",
			"Init project am_copilot (namespace asset_management, --domain-mode fibo), set cross_provider_critics=disabled on the project so it stays on the verified agy harness, attach all 4 files in ./data (sqlite, parquet, pdf, md), show a concise Catalog table plus any scanned PDF page warnings, and pause.",
			{ minWaitMs: 8000, quietMs: 5500, timeoutMs: 300000, holdAfterMs: 2500 },
		);

		// Beat 4: Approve scanned page if flagged & run Stage 2 Ontology Discovery (--wait)
		await runAgentTurn(
			"beat-4-ontology-discovery",
			"Approve Scanned Appendix & Stage 2 Ontology Discovery",
			"Approve any flagged scanned PDF pages and run Stage 2 ontology discovery with --wait. Pause and show any Clarification Holds (with sample rows and options) or the proposed concepts and column coverage before committing Graph A.",
			{ minWaitMs: 10000, quietMs: 5500, timeoutMs: 480000, holdAfterMs: 2500 },
		);

		// Beat 5: Resolve Holds, Commit Graph A & Run DV 2.0 Vault Build (--wait)
		await runAgentTurn(
			"beat-5-holds-and-vault",
			"Resolve Clarification Holds, Commit Graph A & Build DV 2.0 Vault",
			"Answer any open Clarification Holds using the recommended split (keep filer_cik and issuer cik separate as distinct BKCC scopes) and resume. Confirm 100% column coverage, commit Graph A, and run vault build with --policy balanced --wait — pause if any Steward Interrupt occurs.",
			{ minWaitMs: 12000, quietMs: 5500, timeoutMs: 600000, holdAfterMs: 2500 },
		);

		// Beat 6: Resolve Interrupt, Audit Scorecard & Query DuckDB Information Mart
		await runAgentTurn(
			"beat-6-interrupt-duckdb-peek",
			"Resolve Interrupt, Audit Scorecard & Query DuckDB Information Mart",
			"If a Steward Interrupt is open, apply the recommended choice and complete the vault build. Then print concise Markdown tables for vault entities list, scorecard, and fragility, compile and migrate to duckdb_local, and run opendv storage query on a compiled information_mart view to peek at live rows.",
			{ minWaitMs: 10000, quietMs: 5500, timeoutMs: 600000, holdAfterMs: 4000 },
		);
	}

	events.finalVisibleText = await page.evaluate(() => window.__getVisibleText());
	events.totalDurationSec = nowSec();

	await page.close();
	await context.close();
	await browser.close();

	const files = readdirSync(videoDir).filter((f) => f.endsWith(".webm"));
	if (files.length === 0) {
		throw new Error(`No .webm recording found in ${videoDir}`);
	}
	const recordedWebm = join(videoDir, files[0]);
	copyFileSync(recordedWebm, webmOut);
	events.rawWebmPath = webmOut;
	writeFileSync(eventsOut, JSON.stringify(events, null, 2), "utf-8");
	console.log(`Saved raw Web-TTY recording: ${webmOut}`);
	console.log(`Saved timeline events: ${eventsOut}`);
}

main().catch((err) => {
	console.error(err);
	process.exit(1);
});

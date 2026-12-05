import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

const [, , origin, scenesFile, frameDir] = process.argv;
if (!origin || !scenesFile || !frameDir) {
	throw new Error("Usage: node capture_worker.mjs <origin> <scenesJson> <frameDir>");
}

const { readFileSync } = await import("node:fs");
const scenes = JSON.parse(readFileSync(scenesFile, "utf-8"));
mkdirSync(frameDir, { recursive: true });
process.env.NO_PROXY = "127.0.0.1,localhost,::1";

const browser = await chromium.launch({ headless: true });
try {
	const context = await browser.newContext({
		viewport: { width: 1920, height: 1080 },
		deviceScaleFactor: 1,
	});
	const page = await context.newPage();
	for (const scene of scenes) {
		const targetPath = scene.urlPath ?? scene.workbenchRoute ?? "/open-dv/";
		await page.goto(`${origin}${targetPath}`, {
			waitUntil: "networkidle",
			timeout: 15_000,
		});
		await page.evaluate(() => document.fonts.ready);
		await page.waitForTimeout(250);
		if (scene.focusSelector) {
			await page.evaluate((sel) => {
				const hdr = document.querySelector(".site-header");
				if (hdr instanceof HTMLElement) {
					hdr.style.position = "static";
				}
				const el = document.querySelector(sel);
				if (el) {
					const rect = el.getBoundingClientRect();
					const top = rect.top + window.scrollY;
					const pad =
						rect.height < window.innerHeight
							? Math.round((window.innerHeight - rect.height) / 2)
							: 20;
					window.scrollTo(0, Math.max(0, top - pad));
				}
			}, scene.focusSelector);
			await page.waitForTimeout(150);
		}
		const outPng = join(frameDir, `${scene.id}.png`);
		await page.screenshot({ path: outPng });
	}
} finally {
	await browser.close();
}

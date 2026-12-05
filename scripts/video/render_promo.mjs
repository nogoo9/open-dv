import { spawn } from "node:child_process";
import {
	createWriteStream,
	existsSync,
	mkdirSync,
	readFileSync,
	readdirSync,
	statSync,
	writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { extname, join, resolve } from "node:path";
import { createRequire } from "node:module";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

const MIME = {
	".html": "text/html; charset=utf-8",
	".woff2": "font/woff2",
	".jpg": "image/jpeg",
	".png": "image/png",
};

const LIVE_CLIP_SPEC = {
	"intro-ontology": { dir: "live-ontology", startFrac: 0.34, endFrac: 1.0, winStart: 7.0, winEnd: 11.15 },
	"intro-vault": { dir: "live-vault", startFrac: 0.81, endFrac: 1.0, winStart: 7.6, winEnd: 11.99 },
	"intro-evolution": { dir: "live-export", startFrac: 0.65, endFrac: 1.0, winStart: 6.2, winEnd: 10.4 },
};

function startStaticServer(fontsDir, liveDir) {
	const stageHtml = readFileSync(join(import.meta.dirname, "promo_stage.html"));
	const server = createServer((req, res) => {
		const urlPath = (req.url ?? "/").split("?")[0];
		if (urlPath === "/" || urlPath === "/promo_stage.html") {
			res.writeHead(200, { "Content-Type": MIME[".html"] });
			res.end(stageHtml);
			return;
		}
		if (urlPath.startsWith("/fonts/")) {
			const fp = resolve(fontsDir, urlPath.slice("/fonts/".length));
			if (fp.startsWith(fontsDir) && existsSync(fp)) {
				res.writeHead(200, { "Content-Type": MIME[".woff2"] });
				res.end(readFileSync(fp));
				return;
			}
		}
		if (urlPath.startsWith("/live-frames/")) {
			const fp = resolve(liveDir, urlPath.slice("/live-frames/".length));
			if (fp.startsWith(liveDir) && existsSync(fp)) {
				res.writeHead(200, { "Content-Type": MIME[extname(fp)] ?? "application/octet-stream" });
				res.end(readFileSync(fp));
				return;
			}
		}
		res.writeHead(404);
		res.end();
	});
	return new Promise((resolveStart) => {
		server.listen(0, "127.0.0.1", () => {
			const addr = server.address();
			resolveStart({ server, port: addr.port });
		});
	});
}

function loadLiveSlice(liveDir, spec) {
	if (!spec) return [];
	const dir = join(liveDir, spec.dir);
	if (!existsSync(dir)) return [];
	const files = readdirSync(dir)
		.filter((f) => f.endsWith(".jpg"))
		.sort();
	const sIdx = Math.floor(files.length * spec.startFrac);
	const eIdx = Math.max(sIdx + 1, Math.floor(files.length * spec.endFrac));
	return files.slice(sIdx, eIdx).map((f) => `/live-frames/${spec.dir}/${f}`);
}

function encodeSegmentFromStdin(wavPath, durationSec, outMp4, crf) {
	const proc = spawn(
		"ffmpeg",
		[
			"-y",
			"-f",
			"image2pipe",
			"-vcodec",
			"mjpeg",
			"-framerate",
			"30",
			"-i",
			"-",
			"-i",
			wavPath,
			"-c:v",
			"libx264",
			"-crf",
			String(crf),
			"-preset",
			"medium",
			"-pix_fmt",
			"yuv420p",
			"-c:a",
			"aac",
			"-b:a",
			"96k",
			"-shortest",
			"-t",
			durationSec.toFixed(3),
			outMp4,
		],
		{ stdio: ["pipe", "pipe", "pipe"] },
	);
	let stderr = "";
	proc.stderr.on("data", (d) => {
		stderr += d.toString();
	});
	const done = new Promise((res, rej) => {
		proc.on("close", (code) => {
			if (code === 0) res();
			else rej(new Error(`ffmpeg segment failed (${code}): ${stderr}`));
		});
	});
	return { proc, done };
}

function runFfmpegSync(args) {
	const proc = spawn("ffmpeg", args, { stdio: ["ignore", "pipe", "pipe"] });
	let stderr = "";
	proc.stderr.on("data", (d) => {
		stderr += d.toString();
	});
	return new Promise((res, rej) => {
		proc.on("close", (code) => {
			if (code === 0) res();
			else rej(new Error(`ffmpeg failed (${code}): ${stderr}`));
		});
	});
}

async function main() {
	const [, , inputJsonPath] = process.argv;
	if (!inputJsonPath) {
		throw new Error("Usage: node render_promo.mjs <promo-job.json>");
	}
	const job = JSON.parse(readFileSync(inputJsonPath, "utf-8"));
	mkdirSync(job.segDir, { recursive: true });
	mkdirSync(resolve(job.outMp4, ".."), { recursive: true });

	const { server, port } = await startStaticServer(job.fontsDir, job.liveDir);
	const origin = `http://127.0.0.1:${port}`;
	let browser;

	try {
		browser = await chromium.launch({ headless: true });
		const context = await browser.newContext({
			viewport: { width: 1920, height: 1080 },
			deviceScaleFactor: 1,
		});
		const page = await context.newPage();
		await page.goto(origin, { waitUntil: "networkidle" });
		await page.evaluate(() => document.fonts.ready);

		if (job.posterWebp) {
			const posterPng = join(job.segDir, "poster.png");
			await page.evaluate(() => window.renderPoster());
			await page.screenshot({ path: posterPng });
			await runFfmpegSync([
				"-y",
				"-i",
				posterPng,
				"-vf",
				"scale=1280:720:flags=lanczos",
				"-quality",
				"85",
				job.posterWebp,
			]);
		}

		for (const crf of [24, 28]) {
			const segPaths = [];
			for (const seg of job.segments) {
				const spec = LIVE_CLIP_SPEC[seg.id];
				const liveSlice = loadLiveSlice(job.liveDir, spec);
				const fps = 30;
				const totalFrames = Math.max(1, Math.round(seg.durationSec * fps));
				const segMp4 = join(job.segDir, `${seg.id}.mp4`);
				segPaths.push(segMp4);

				const cdp = await context.newCDPSession(page);
				const { proc, done } = encodeSegmentFromStdin(
					seg.wavPath,
					seg.durationSec,
					segMp4,
					crf,
				);

				for (let f = 0; f < totalFrames; f++) {
					const tSec = f / fps;
					let liveUrl = "";
					if (spec && liveSlice.length && tSec >= spec.winStart && tSec < spec.winEnd) {
						const frac = (tSec - spec.winStart) / Math.max(0.01, spec.winEnd - spec.winStart);
						const idx = Math.min(liveSlice.length - 1, Math.floor(frac * liveSlice.length));
						liveUrl = liveSlice[idx];
					}
					await page.evaluate(
						async ([sid, t, dur, lUrl]) => {
							window.renderFrame(sid, t, dur, lUrl);
							const img = document.querySelector("img.win-img");
							if (img && lUrl && !img.complete) {
								await new Promise((r) => {
									img.onload = r;
									img.onerror = r;
								});
							}
						},
						[seg.id, tSec, seg.durationSec, liveUrl],
					);
					const { data } = await cdp.send("Page.captureScreenshot", {
						format: "jpeg",
						quality: 90,
					});
					const buf = Buffer.from(data, "base64");
					if (!proc.stdin.write(buf)) {
						await new Promise((r) => proc.stdin.once("drain", r));
					}
				}
				proc.stdin.end();
				await done;
				await cdp.detach();
				console.log(`Encoded ${seg.id} (${totalFrames} frames @ crf=${crf})`);
			}

			const listPath = join(job.segDir, "concat-list.txt");
			writeFileSync(
				listPath,
				`${segPaths.map((p) => `file '${p.replaceAll("\\", "/")}'`).join("\n")}\n`,
				"utf-8",
			);
			await runFfmpegSync([
				"-y",
				"-f",
				"concat",
				"-safe",
				"0",
				"-i",
				listPath,
				"-c",
				"copy",
				"-movflags",
				"+faststart",
				job.outMp4,
			]);

			const sizeBytes = statSync(job.outMp4).size;
			console.log(`Muxed promo video (${sizeBytes} bytes, crf=${crf}) -> ${job.outMp4}`);
			if (!job.maxBytes || sizeBytes <= job.maxBytes) break;
			if (crf === 28) {
				throw new Error(`Promo video ${sizeBytes} exceeds maxBytes ${job.maxBytes}`);
			}
		}
	} finally {
		if (browser) await browser.close();
		server.close();
	}
}

await main();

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

		if (job.posterWebp || job.thumbnailPng) {
			const posterPng = join(job.segDir, "poster.png");
			await page.evaluate(() => window.renderPoster());
			await page.screenshot({ path: posterPng });
			if (job.posterWebp) {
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
			if (job.thumbnailPng) {
				await runFfmpegSync([
					"-y",
					"-i",
					posterPng,
					"-vf",
					"scale=1280:720:flags=lanczos",
					job.thumbnailPng,
				]);
			}
		}

		for (const crf of [24, 28]) {
			const segPaths = [];
			for (const seg of job.segments) {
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
					await page.evaluate(
						async ([sid, t, dur]) => {
							window.renderFrame(sid, t, dur);
							const imgs = [...document.querySelectorAll("#app img")];
							await Promise.all(
								imgs.map((img) =>
									img.complete
										? Promise.resolve()
										: new Promise((r) => {
												img.onload = r;
												img.onerror = r;
											}),
								),
							);
						},
						[seg.id, tSec, seg.durationSec],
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
			const voiceOnlyMp4 = join(job.segDir, `voice-only-crf${crf}.mp4`);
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
				voiceOnlyMp4,
			]);

			const totalDur = job.segments.reduce((s, x) => s + x.durationSec, 0);
			const tickTimesSec = [3.6, 7.4];
			let acc = 0;
			for (const seg of job.segments) {
				if (acc > 0.5) tickTimesSec.push(acc);
				acc += seg.durationSec;
			}
			const tickInputs = tickTimesSec.map((ts, idx) => {
				const ms = Math.round(ts * 1000);
				const freq = idx < 2 ? 640 : 880;
				return `sine=f=${freq}:d=0.045,afade=t=out:st=0.008:d=0.037,adelay=${ms}:all=1[tk${idx}]`;
			});
			const tickMix = `${tickTimesSec.map((_, i) => `[tk${i}]`).join("")}amix=inputs=${tickTimesSec.length}:normalize=0,volume=0.08[ticks]`;
			const padFilter = `sine=f=110:d=${totalDur.toFixed(2)}[s1];sine=f=164.81:d=${totalDur.toFixed(2)}[s2];sine=f=220:d=${totalDur.toFixed(2)}[s3];[s1][s2][s3]amix=inputs=3:normalize=0,lowpass=f=540,tremolo=f=0.22:d=0.18,afade=t=in:st=0:d=1.5,afade=t=out:st=${Math.max(1, totalDur - 2.5).toFixed(2)}:d=2.5,volume=0.035[pad]`;
			const filterGraph = `${padFilter};${tickInputs.join(";")};${tickMix};[0:a][pad][ticks]amix=inputs=3:duration=first:normalize=0,alimiter=limit=0.92[aout]`;

			await runFfmpegSync([
				"-y",
				"-i",
				voiceOnlyMp4,
				"-filter_complex",
				filterGraph,
				"-map",
				"0:v",
				"-map",
				"[aout]",
				"-c:v",
				"copy",
				"-c:a",
				"aac",
				"-b:a",
				"128k",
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

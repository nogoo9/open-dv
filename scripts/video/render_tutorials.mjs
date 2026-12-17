import { execFileSync, spawn } from "node:child_process";
import {
	copyFileSync,
	existsSync,
	mkdirSync,
	readFileSync,
	readdirSync,
	statSync,
	writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { extname, join, resolve } from "node:path";

const require = createRequire(
	resolve(
		import.meta.dirname,
		"../../apps/opendv-website/node_modules/@playwright/test/package.json",
	),
);
const { chromium } = require("@playwright/test");

function resolveUploadPackDir(repoRoot) {
	const override = process.env.OPENDV_YOUTUBE_UPLOAD_PACK_DIR?.trim();
	if (override) return resolve(override);
	try {
		const raw = execFileSync("git", ["-C", repoRoot, "rev-parse", "--git-common-dir"], {
			encoding: "utf-8",
		}).trim();
		if (raw) {
			return join(resolve(repoRoot, raw, ".."), ".dev", "youtube-upload-pack");
		}
	} catch {
		// Fall back to repoRoot/.dev/youtube-upload-pack when not inside a git worktree
	}
	return join(repoRoot, ".dev", "youtube-upload-pack");
}

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const OUT_UPLOAD_DIR = resolveUploadPackDir(REPO_ROOT);
const CACHE_ROOT = join(REPO_ROOT, ".dev", "video-cache", "tutorials");
const FRAMES_ROOT = join(CACHE_ROOT, "frames");
const SEGS_ROOT = join(CACHE_ROOT, "segs");
const PUB_TUT_DIR = join(
	REPO_ROOT,
	"apps",
	"opendv-website",
	"public",
	"video",
	"tutorials",
);
const WEBSITE_DATA_OUT = join(
	REPO_ROOT,
	"apps",
	"opendv-website",
	"src",
	"data",
	"tutorials-data.json",
);
const FONTS_DIR = join(REPO_ROOT, "apps", "opendv-website", "public", "fonts");

const MIME = {
	".html": "text/html; charset=utf-8",
	".woff2": "font/woff2",
	".jpg": "image/jpeg",
	".png": "image/png",
};

function startStaticServer() {
	const stageHtml = readFileSync(join(import.meta.dirname, "tutorial_stage.html"));
	const server = createServer((req, res) => {
		const urlPath = (req.url ?? "/").split("?")[0];
		if (urlPath === "/" || urlPath === "/tutorial_stage.html") {
			res.writeHead(200, { "Content-Type": MIME[".html"] });
			res.end(stageHtml);
			return;
		}
		if (urlPath.startsWith("/fonts/")) {
			const fp = resolve(FONTS_DIR, urlPath.slice("/fonts/".length));
			if (fp.startsWith(FONTS_DIR) && existsSync(fp)) {
				res.writeHead(200, { "Content-Type": MIME[".woff2"] });
				res.end(readFileSync(fp));
				return;
			}
		}
		if (urlPath.startsWith("/frames/")) {
			const fp = resolve(FRAMES_ROOT, urlPath.slice("/frames/".length));
			if (fp.startsWith(FRAMES_ROOT) && existsSync(fp)) {
				res.writeHead(200, {
					"Content-Type": MIME[extname(fp)] ?? "application/octet-stream",
				});
				res.end(readFileSync(fp));
				return;
			}
		}
		res.writeHead(404);
		res.end();
	});
	return new Promise((resStart) => {
		server.listen(0, "127.0.0.1", () => {
			resStart({ server, port: server.address().port });
		});
	});
}

function listBeatFrames(tutId, beatId) {
	const dir = join(FRAMES_ROOT, tutId, beatId);
	if (!existsSync(dir)) return [];
	return readdirSync(dir)
		.filter((f) => f.endsWith(".jpg"))
		.sort()
		.map((f) => `/frames/${tutId}/${beatId}/${f}`);
}

function encodePipe(audioWav, durationSec, outMp4) {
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
			audioWav,
			"-c:v",
			"libx264",
			"-crf",
			"26",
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
			"-movflags",
			"+faststart",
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
			else rej(new Error(`ffmpeg exited ${code}: ${stderr}`));
		});
	});
	return { proc, done };
}

function runFfmpeg(args) {
	const proc = spawn("ffmpeg", args, { stdio: ["ignore", "pipe", "pipe"] });
	let stderr = "";
	proc.stderr.on("data", (d) => {
		stderr += d.toString();
	});
	return new Promise((res, rej) => {
		proc.on("close", (code) => {
			if (code === 0) res();
			else rej(new Error(`ffmpeg exited ${code}: ${stderr}`));
		});
	});
}

function fmtMmSs(sec) {
	const s = Math.max(0, Math.floor(sec));
	const m = Math.floor(s / 60);
	const rem = s % 60;
	return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

async function main() {
	const args = process.argv.slice(2);
	const postersOnly = args.includes("--posters-only");
	const onlyArg = args.find((a) => a.startsWith("--only="))?.slice(7);
	const onlySet = onlyArg ? new Set(onlyArg.split(",").filter(Boolean)) : null;

	const manifest = JSON.parse(
		readFileSync(join(import.meta.dirname, "tutorials_manifest.json"), "utf-8"),
	);
	const timeline = JSON.parse(
		readFileSync(join(CACHE_ROOT, "timeline.json"), "utf-8"),
	);
	const captureMeta = JSON.parse(
		readFileSync(join(CACHE_ROOT, "capture-meta.json"), "utf-8"),
	);

	mkdirSync(PUB_TUT_DIR, { recursive: true });
	mkdirSync(OUT_UPLOAD_DIR, { recursive: true });
	mkdirSync(SEGS_ROOT, { recursive: true });

	const { server, port } = await startStaticServer();
	const origin = `http://127.0.0.1:${port}`;
	let browser;
	const siteTutorials = [];

	try {
		browser = await chromium.launch({ headless: true });
		const context = await browser.newContext({
			viewport: { width: 1920, height: 1080 },
			deviceScaleFactor: 1,
		});
		const page = await context.newPage();
		await page.goto(origin, { waitUntil: "networkidle" });
		await page.evaluate(() => document.fonts.ready);
		const cdp = await context.newCDPSession(page);

		for (const tut of manifest.tutorials) {
			const tl = timeline[tut.id];
			const cap = captureMeta[tut.id] ?? {};
			if (!tl) throw new Error(`Missing timeline for ${tut.id}`);

			const skipEncode = postersOnly || (onlySet && !onlySet.has(tut.id));
			const fps = 30;
			const totalFrames = Math.max(1, Math.round(tl.durationSec * fps));
			const outMp4 = join(OUT_UPLOAD_DIR, `${tut.id}.mp4`);
			const posterWebp = join(PUB_TUT_DIR, `${tut.id}-poster.webp`);
			const posterPng = join(SEGS_ROOT, `${tut.id}-poster.png`);

			const beatFrames = tl.beats.map((b) => ({
				beat: b,
				frames: listBeatFrames(tut.id, b.id),
				meta: cap[b.id] ?? { frameCount: 0, zoomRect: null, zoomAtFrac: 0.2 },
			}));

			const posterTarget =
				[...beatFrames].reverse().find((x) => x.beat.zoom && x.meta.zoomRect) ??
				beatFrames[beatFrames.length - 1];
			if (
				posterTarget &&
				posterTarget.frames.length > 0 &&
				(!onlySet || onlySet.has(tut.id))
			) {
				const pFrac = Math.min(
					0.95,
					Math.max(0.88, (posterTarget.meta.zoomAtFrac ?? 0.5) + 0.14),
				);
				const pIdx = Math.min(
					posterTarget.frames.length - 1,
					Math.floor(posterTarget.frames.length * pFrac),
				);
				const pFrame = posterTarget.frames[pIdx];
				const zSpec =
					posterTarget.beat.zoom && posterTarget.meta.zoomRect
						? {
								blend: 1,
								scale: posterTarget.beat.zoom.scale,
								rect: posterTarget.meta.zoomRect,
								eyebrow: `Tutorial ${String(tut.number).padStart(2, "0")} · Output Zoom`,
								calloutTitle: posterTarget.beat.zoom.calloutTitle,
								calloutBody: posterTarget.beat.zoom.calloutBody,
							}
						: null;
				await page.evaluate(
					async ([fUrl, z]) => {
						window.renderTutorialFrame(fUrl, z);
						const im = document.getElementById("frame-img");
						if (im && !im.complete) {
							await new Promise((r) => {
								im.onload = r;
								im.onerror = r;
							});
						}
					},
					[pFrame, zSpec],
				);
				await page.screenshot({ path: posterPng });
				await runFfmpeg([
					"-y",
					"-i",
					posterPng,
					"-vf",
					"scale=1280:720:flags=lanczos",
					"-quality",
					"85",
					posterWebp,
				]);
				copyFileSync(posterWebp, join(OUT_UPLOAD_DIR, `${tut.id}-poster.webp`));
				const srtPath = join(PUB_TUT_DIR, `${tut.id}.srt`);
				if (existsSync(srtPath)) {
					copyFileSync(srtPath, join(OUT_UPLOAD_DIR, `${tut.id}.srt`));
				}
			}

			if (!skipEncode) {
				const { proc, done } = encodePipe(tl.audioWav, tl.durationSec, outMp4);

				for (let f = 0; f < totalFrames; f++) {
					const t = f / fps;
					const active =
						beatFrames.find((x) => t >= x.beat.startSec && t < x.beat.endSec) ??
						beatFrames[beatFrames.length - 1];
					const b = active.beat;
					const localDur = Math.max(0.05, b.durationSec);
					const localT = Math.max(0, t - b.startSec);
					const frac = Math.min(0.999, localT / localDur);
					const fIdx = Math.min(
						Math.max(0, active.frames.length - 1),
						Math.floor(frac * active.frames.length),
					);
					const fUrl = active.frames[fIdx] ?? "";

					let zSpec = null;
					if (b.zoom && active.meta.zoomRect) {
						const startZoomT = active.meta.zoomAtFrac * localDur;
						if (localT >= startZoomT) {
							const ramp = Math.min(1, (localT - startZoomT) / 0.65);
							zSpec = {
								blend: ramp,
								scale: b.zoom.scale,
								rect: active.meta.zoomRect,
								eyebrow: `Tutorial ${String(tut.number).padStart(2, "0")} · Output Analysis`,
								calloutTitle: b.zoom.calloutTitle,
								calloutBody: b.zoom.calloutBody,
							};
						}
					}

					await page.evaluate(
						async ([url, z]) => {
							window.renderTutorialFrame(url, z);
							const im = document.getElementById("frame-img");
							if (im && url && !im.complete) {
								await new Promise((r) => {
									im.onload = r;
									im.onerror = r;
								});
							}
						},
						[fUrl, zSpec],
					);
					const { data } = await cdp.send("Page.captureScreenshot", {
						format: "jpeg",
						quality: 88,
					});
					const buf = Buffer.from(data, "base64");
					if (!proc.stdin.write(buf)) {
						await new Promise((r) => proc.stdin.once("drain", r));
					}
				}

				proc.stdin.end();
				await done;
				const bytes = statSync(outMp4).size;
				console.log(`Rendered ${tut.id}.mp4 (${totalFrames} frames, ${bytes} bytes)`);
			}

			siteTutorials.push({
				id: tut.id,
				number: tut.number,
				stageLabel: tut.stageLabel,
				title: tut.title,
				summary: tut.summary,
				durationLabel: fmtMmSs(tl.durationSec),
				durationSec: Math.round(tl.durationSec),
				keyMetric: tut.keyMetric,
				routeHint: tut.routeHint,
				videoPath: `/video/tutorials/${tut.id}.mp4`,
				posterPath: `/video/tutorials/${tut.id}-poster.webp`,
				vttPath: `/video/tutorials/${tut.id}.vtt`,
				srtPath: `/video/tutorials/${tut.id}.srt`,
				interactions: tut.interactions,
				outputAnalysis: tut.outputAnalysis,
				beats: tl.beats.map((b) => ({
					id: b.id,
					label: b.label,
					timestamp: fmtMmSs(b.startSec),
					startSec: Math.floor(b.startSec),
					endSec: Math.ceil(b.endSec),
					narration: b.narration,
					zoomTitle: b.zoom?.calloutTitle ?? null,
				})),
			});
		}
		await cdp.detach();
	} finally {
		if (browser) await browser.close();
		server.close();
	}

	writeFileSync(WEBSITE_DATA_OUT, `${JSON.stringify(siteTutorials, null, 2)}\n`, "utf-8");
	console.log(`Wrote ${siteTutorials.length} tutorials metadata -> ${WEBSITE_DATA_OUT}`);
}

await main();

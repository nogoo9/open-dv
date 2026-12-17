import { copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { buildSite } from "../../apps/opendv-website/src/build";
import {
	buildMeasuredTimeline,
	updateChaptersManifest,
	writeCaptionArtifacts,
} from "./captions";
import { captureScenes } from "./capture";
import { muxVideoScenes } from "./mux";
import {
	type NarratorConfig,
	type VideoSceneSpec,
	synthesizeSceneAudio,
} from "./tts";

interface ManifestSchema {
	readonly narrator: NarratorConfig;
	readonly intro: readonly VideoSceneSpec[];
	readonly walkthrough: readonly VideoSceneSpec[];
}

function resolveUploadPackDir(repoRoot: string): string {
	const override = process.env.OPENDV_YOUTUBE_UPLOAD_PACK_DIR?.trim();
	if (override) return resolve(override);
	const gitCommon = Bun.spawnSync(["git", "-C", repoRoot, "rev-parse", "--git-common-dir"]);
	if (gitCommon.exitCode === 0) {
		const raw = gitCommon.stdout.toString("utf-8").trim();
		if (raw) {
			return join(resolve(repoRoot, raw, ".."), ".dev", "youtube-upload-pack");
		}
	}
	return join(repoRoot, ".dev", "youtube-upload-pack");
}

const REPO_ROOT = resolve(import.meta.dir, "../..");
const SITE_ROOT = join(REPO_ROOT, "apps", "opendv-website");
const CACHE_ROOT = join(REPO_ROOT, ".dev", "video-cache");
const OUT_DEV_DIR = resolveUploadPackDir(REPO_ROOT);
const INTRO_MAX_BYTES = 10 * 1024 * 1024;

function parseArgs(argv: readonly string[]): {
	target: "intro" | "walkthrough" | "all";
	silentFallback: boolean;
	workbenchUrl?: string | undefined;
} {
	let target: "intro" | "walkthrough" | "all" = "intro";
	let silentFallback = false;
	let workbenchUrl: string | undefined;

	for (let i = 0; i < argv.length; i++) {
		const a = argv[i];
		if (a === "--silent-fallback") silentFallback = true;
		else if (a === "--target" && argv[i + 1]) {
			const val = argv[i + 1];
			if (val === "intro" || val === "walkthrough" || val === "all") {
				target = val;
			}
			i++;
		} else if (a === "--workbench-url" && argv[i + 1]) {
			workbenchUrl = argv[i + 1];
			i++;
		}
	}
	return { target, silentFallback, workbenchUrl };
}

function runNodeScript(scriptName: string, args: readonly string[] = []): void {
	const proc = Bun.spawnSync(["node", join(import.meta.dir, scriptName), ...args], {
		stdout: "inherit",
		stderr: "inherit",
		env: { ...process.env, NO_PROXY: "127.0.0.1,localhost,::1" },
	});
	if (proc.exitCode !== 0) {
		throw new Error(`${scriptName} exited with code ${proc.exitCode}`);
	}
}

async function runTarget(
	name: "intro" | "walkthrough",
	narrator: NarratorConfig,
	scenes: readonly VideoSceneSpec[],
	options: {
		readonly silentFallback: boolean;
		readonly baseUrl?: string | undefined;
	},
): Promise<void> {
	const audio = scenes.map((s) =>
		synthesizeSceneAudio(narrator, s, join(CACHE_ROOT, "wav"), {
			silentFallback: options.silentFallback,
		}),
	);
	const measured = buildMeasuredTimeline(
		scenes,
		audio.map((a) => a.durationSec),
	);

	const pubVideoDir = join(SITE_ROOT, "public", "video");
	mkdirSync(OUT_DEV_DIR, { recursive: true });
	const outMp4 =
		name === "intro"
			? join(OUT_DEV_DIR, "opendv-intro-1080p30.mp4")
			: join(OUT_DEV_DIR, "opendv-walkthrough-1080p30.mp4");

	if (name === "intro") {
		const liveDir = join(CACHE_ROOT, "live-frames");
		const hasLive =
			existsSync(join(liveDir, "live-ontology")) &&
			existsSync(join(liveDir, "live-vault")) &&
			existsSync(join(liveDir, "live-export"));
		if (!hasLive || Bun.argv.includes("--refresh-live")) {
			runNodeScript("capture_live_clips.mjs");
		}
		const segDir = join(CACHE_ROOT, "segs", "intro-promo");
		mkdirSync(segDir, { recursive: true });
		const jobFile = join(segDir, "promo-job.json");
		writeFileSync(
			jobFile,
			JSON.stringify({
				fontsDir: join(SITE_ROOT, "public", "fonts"),
				liveDir,
				segDir,
				outMp4,
				posterWebp: join(pubVideoDir, "opendv-intro-poster.webp"),
				thumbnailPng: join(pubVideoDir, "youtube-thumbnail-1280x720.png"),
				maxBytes: INTRO_MAX_BYTES,
				segments: scenes.map((s, idx) => ({
					id: s.id,
					wavPath: audio[idx]?.wavPath ?? "",
					durationSec: audio[idx]?.durationSec ?? s.fallbackSec,
				})),
			}),
			"utf-8",
		);
		runNodeScript("render_promo.mjs", [jobFile]);
	} else {
		const frames = await captureScenes(scenes, join(CACHE_ROOT, "frames"), {
			baseUrl: options.baseUrl,
			screenshotsDir: join(SITE_ROOT, "public", "screenshots"),
		});
		const segments = scenes.map((s, idx) => ({
			id: s.id,
			framePng: frames.get(s.id) ?? "",
			wavPath: audio[idx]?.wavPath ?? "",
			durationSec: audio[idx]?.durationSec ?? s.fallbackSec,
		}));
		const sizeBytes = muxVideoScenes(
			segments,
			join(CACHE_ROOT, "segs", name),
			outMp4,
			undefined,
		);
		console.log(`Built ${name} (${sizeBytes} bytes) -> ${outMp4}`);
	}

	writeCaptionArtifacts(
		measured,
		join(pubVideoDir, `opendv-${name}-en.vtt`),
		join(pubVideoDir, `opendv-${name}-en.srt`),
		name === "walkthrough"
			? join(pubVideoDir, "youtube-chapters.txt")
			: undefined,
	);
	copyFileSync(
		join(pubVideoDir, `opendv-${name}-en.srt`),
		join(OUT_DEV_DIR, `opendv-${name}-en.srt`),
	);
	if (name === "intro") {
		const thumbPath = join(pubVideoDir, "youtube-thumbnail-1280x720.png");
		if (existsSync(thumbPath)) {
			copyFileSync(thumbPath, join(OUT_DEV_DIR, "youtube-thumbnail-1280x720.png"));
		}
	} else {
		const chaptersPath = join(pubVideoDir, "youtube-chapters.txt");
		if (existsSync(chaptersPath)) {
			copyFileSync(chaptersPath, join(OUT_DEV_DIR, "youtube-chapters.txt"));
		}
	}
	updateChaptersManifest(
		join(SITE_ROOT, "src", "data", "video-chapters.json"),
		name,
		measured,
	);

	console.log(`Updated captions & chapters for ${name} -> ${outMp4}`);
}

async function main(): Promise<void> {
	const args = parseArgs(Bun.argv.slice(2));
	const manifest = JSON.parse(
		readFileSync(join(import.meta.dir, "manifest.json"), "utf-8"),
	) as ManifestSchema;

	if (!existsSync(join(SITE_ROOT, "dist", "index.html"))) {
		await buildSite({ basePath: "/open-dv" });
	}

	if (args.target === "intro" || args.target === "all") {
		await runTarget("intro", manifest.narrator, manifest.intro, {
			silentFallback: args.silentFallback,
		});
	}
	if (args.target === "walkthrough" || args.target === "all") {
		if (!args.workbenchUrl && !args.silentFallback) {
			throw new Error(
				"Pass --workbench-url http://127.0.0.1:8420 when rendering walkthrough video.",
			);
		}
		await runTarget("walkthrough", manifest.narrator, manifest.walkthrough, {
			silentFallback: args.silentFallback,
			baseUrl: args.workbenchUrl ?? "http://127.0.0.1:8420",
		});
	}
}

await main();

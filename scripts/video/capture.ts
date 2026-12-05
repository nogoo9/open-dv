import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { startPreviewServer } from "../../apps/opendv-website/src/preview";
import type { VideoSceneSpec } from "./tts";

function convertPosterWebp(pngPath: string, webpPath: string): void {
	mkdirSync(dirname(webpPath), { recursive: true });
	const proc = Bun.spawnSync(
		[
			"ffmpeg",
			"-y",
			"-i",
			pngPath,
			"-vf",
			"scale=1280:720:flags=lanczos",
			"-quality",
			"82",
			webpPath,
		],
		{ stdout: "pipe", stderr: "pipe" },
	);
	if (proc.exitCode !== 0) {
		throw new Error(
			`ffmpeg poster conversion failed: ${proc.stderr.toString("utf-8")}`,
		);
	}
}

export async function captureScenes(
	scenes: readonly VideoSceneSpec[],
	frameDir: string,
	options: {
		readonly baseUrl?: string | undefined;
		readonly posterOutWebp?: string | undefined;
		readonly screenshotsDir?: string | undefined;
	},
): Promise<Map<string, string>> {
	mkdirSync(frameDir, { recursive: true });
	const scenesJson = join(frameDir, "capture-scenes.json");
	writeFileSync(scenesJson, JSON.stringify(scenes), "utf-8");

	const server = options.baseUrl
		? null
		: startPreviewServer({ port: 0, basePath: "/open-dv" });
	const origin = options.baseUrl ?? `http://127.0.0.1:${server?.port ?? 4173}`;
	const workerPath = resolve(import.meta.dir, "capture_worker.mjs");

	try {
		const proc = Bun.spawn(["node", workerPath, origin, scenesJson, frameDir], {
			stdout: "inherit",
			stderr: "inherit",
			env: { ...process.env, NO_PROXY: "127.0.0.1,localhost,::1" },
		});
		const exitCode = await proc.exited;
		if (exitCode !== 0) {
			throw new Error(`Node Playwright capture_worker exited with ${exitCode}`);
		}
	} finally {
		server?.stop(true);
	}

	const frames = new Map<string, string>();
	for (let i = 0; i < scenes.length; i++) {
		const scene = scenes[i];
		if (!scene) continue;
		const outPng = join(frameDir, `${scene.id}.png`);
		frames.set(scene.id, outPng);
		if (i === 0 && options.posterOutWebp) {
			convertPosterWebp(outPng, options.posterOutWebp);
		}
		if (scene.stageStill && options.screenshotsDir) {
			convertPosterWebp(outPng, join(options.screenshotsDir, scene.stageStill));
		}
	}
	return frames;
}

import { createHash } from "node:crypto";
import { existsSync, mkdirSync } from "node:fs";
import { join } from "node:path";

export interface NarratorConfig {
	readonly model: string;
	readonly voice: string;
	readonly speakingRate: number;
	readonly targetLufs: number;
}

export interface VideoSceneSpec {
	readonly id: string;
	readonly title: string;
	readonly summary: string;
	readonly narration: string;
	readonly fallbackSec: number;
	readonly tailSilenceSec?: number | undefined;
	readonly urlPath?: string | undefined;
	readonly focusSelector?: string | undefined;
	readonly workbenchRoute?: string | undefined;
	readonly stageStill?: string | undefined;
}

export interface AudioClipResult {
	readonly wavPath: string;
	readonly durationSec: number;
}

function runBin(bin: string, args: readonly string[]): string {
	const proc = Bun.spawnSync([bin, ...args], {
		stdout: "pipe",
		stderr: "pipe",
	});
	if (proc.exitCode !== 0) {
		const err = proc.stderr.toString("utf-8").trim();
		throw new Error(`${bin} failed (exit ${proc.exitCode}): ${err}`);
	}
	return proc.stdout.toString("utf-8").trim();
}

export function probeDurationSec(filePath: string): number {
	const out = runBin("ffprobe", [
		"-v",
		"error",
		"-show_entries",
		"format=duration",
		"-of",
		"default=noprint_wrappers=1:nokey=1",
		filePath,
	]);
	const val = Number(out);
	if (!Number.isFinite(val) || val <= 0) {
		throw new Error(`Invalid duration from ffprobe for ${filePath}: ${out}`);
	}
	return val;
}

export function synthesizeSceneAudio(
	narrator: NarratorConfig,
	scene: VideoSceneSpec,
	cacheDir: string,
	options: { readonly silentFallback: boolean },
): AudioClipResult {
	mkdirSync(cacheDir, { recursive: true });
	const tailPad =
		scene.tailSilenceSec && scene.tailSilenceSec > 0 ? scene.tailSilenceSec : 0;
	const digest = createHash("sha256")
		.update(
			JSON.stringify({
				model: narrator.model,
				voice: narrator.voice,
				speakingRate: narrator.speakingRate,
				targetLufs: narrator.targetLufs,
				narration: scene.narration,
				tailSilenceSec: tailPad,
				silentFallback: options.silentFallback,
				fallbackSec: options.silentFallback ? scene.fallbackSec : null,
			}),
		)
		.digest("hex")
		.slice(0, 16);

	const rawWav = join(cacheDir, `${scene.id}-${digest}-raw.wav`);
	const normWav = join(cacheDir, `${scene.id}-${digest}.wav`);

	if (!existsSync(normWav)) {
		if (options.silentFallback) {
			runBin("ffmpeg", [
				"-y",
				"-f",
				"lavfi",
				"-i",
				"anullsrc=r=24000:cl=mono",
				"-t",
				String(scene.fallbackSec + tailPad),
				"-acodec",
				"pcm_s16le",
				normWav,
			]);
		} else {
			runBin("gemini-api", [
				"tts",
				scene.narration,
				"-m",
				narrator.model,
				"-v",
				narrator.voice,
				"--out",
				rawWav,
			]);
			const af =
				tailPad > 0
					? `loudnorm=I=${narrator.targetLufs}:TP=-1.5:LRA=11,apad=pad_dur=${tailPad}`
					: `loudnorm=I=${narrator.targetLufs}:TP=-1.5:LRA=11`;
			runBin("ffmpeg", [
				"-y",
				"-i",
				rawWav,
				"-af",
				af,
				"-ar",
				"24000",
				"-ac",
				"1",
				normWav,
			]);
		}
	}

	return { wavPath: normWav, durationSec: probeDurationSec(normWav) };
}

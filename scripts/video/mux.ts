import { mkdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

export interface MuxSegmentInput {
	readonly id: string;
	readonly framePng: string;
	readonly wavPath: string;
	readonly durationSec: number;
}

function runFfmpeg(args: readonly string[]): void {
	const proc = Bun.spawnSync(["ffmpeg", ...args], {
		stdout: "pipe",
		stderr: "pipe",
	});
	if (proc.exitCode !== 0) {
		throw new Error(
			`ffmpeg failed (exit ${proc.exitCode}): ${proc.stderr.toString("utf-8")}`,
		);
	}
}

export function muxVideoScenes(
	segments: readonly MuxSegmentInput[],
	segDir: string,
	outMp4: string,
	maxBytes?: number,
): number {
	mkdirSync(segDir, { recursive: true });
	mkdirSync(dirname(outMp4), { recursive: true });
	const segPaths: string[] = [];

	for (const seg of segments) {
		const segMp4 = join(segDir, `${seg.id}.mp4`);
		runFfmpeg([
			"-y",
			"-loop",
			"1",
			"-i",
			seg.framePng,
			"-i",
			seg.wavPath,
			"-c:v",
			"libx264",
			"-tune",
			"stillimage",
			"-r",
			"30",
			"-pix_fmt",
			"yuv420p",
			"-c:a",
			"aac",
			"-b:a",
			"96k",
			"-shortest",
			"-t",
			seg.durationSec.toFixed(3),
			segMp4,
		]);
		segPaths.push(segMp4);
	}

	const listPath = join(segDir, "concat-list.txt");
	const listBody = segPaths
		.map((p) => `file '${p.replaceAll("\\", "/").replaceAll("'", "'\\''")}'`)
		.join("\n");
	writeFileSync(listPath, `${listBody}\n`, "utf-8");

	runFfmpeg([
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
		outMp4,
	]);

	const sizeBytes = statSync(outMp4).size;
	if (maxBytes !== undefined && sizeBytes > maxBytes) {
		throw new Error(
			`Output video ${outMp4} is ${sizeBytes} bytes, exceeding ${maxBytes}-byte budget.`,
		);
	}
	return sizeBytes;
}

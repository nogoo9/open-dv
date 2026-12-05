import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import type { VideoSceneSpec } from "./tts";

export interface MeasuredScene extends VideoSceneSpec {
	readonly startSec: number;
	readonly endSec: number;
}

function fmtVttTime(sec: number): string {
	const wholeMs = Math.round(sec * 1000);
	const ms = wholeMs % 1000;
	const totalSec = Math.floor(wholeMs / 1000);
	const s = totalSec % 60;
	const m = Math.floor(totalSec / 60) % 60;
	const h = Math.floor(totalSec / 3600);
	const pad2 = (n: number) => String(n).padStart(2, "0");
	const pad3 = (n: number) => String(n).padStart(3, "0");
	return `${pad2(h)}:${pad2(m)}:${pad2(s)}.${pad3(ms)}`;
}

function fmtMmSs(sec: number): string {
	const total = Math.floor(sec);
	const m = String(Math.floor(total / 60)).padStart(2, "0");
	const s = String(total % 60).padStart(2, "0");
	return `${m}:${s}`;
}

export function buildMeasuredTimeline(
	scenes: readonly VideoSceneSpec[],
	durationsSec: readonly number[],
): MeasuredScene[] {
	let cursor = 0;
	return scenes.map((scene, idx) => {
		const dur = durationsSec[idx] ?? scene.fallbackSec;
		const startSec = Math.round(cursor);
		cursor += dur;
		const endSec = Math.round(cursor);
		return { ...scene, startSec, endSec };
	});
}

export function writeCaptionArtifacts(
	measured: readonly MeasuredScene[],
	vttPath: string,
	srtPath: string,
	ytChaptersPath?: string,
): void {
	mkdirSync(dirname(vttPath), { recursive: true });
	const vttLines = ["WEBVTT", ""];
	const srtLines: string[] = [];

	measured.forEach((m, i) => {
		const startV = fmtVttTime(m.startSec);
		const endV = fmtVttTime(m.endSec);
		vttLines.push(`${i + 1}`, `${startV} --> ${endV}`, m.narration, "");
		srtLines.push(
			`${i + 1}`,
			`${startV.replace(".", ",")} --> ${endV.replace(".", ",")}`,
			m.narration,
			"",
		);
	});

	writeFileSync(vttPath, vttLines.join("\n"), "utf-8");
	writeFileSync(srtPath, srtLines.join("\n"), "utf-8");
	if (ytChaptersPath) {
		const yt = measured
			.map((m) => `${fmtMmSs(m.startSec)} ${m.title}`)
			.join("\n");
		writeFileSync(ytChaptersPath, `${yt}\n`, "utf-8");
	}
}

export function updateChaptersManifest(
	manifestOutPath: string,
	target: "intro" | "walkthrough",
	measured: readonly MeasuredScene[],
): void {
	const existing = JSON.parse(readFileSync(manifestOutPath, "utf-8")) as {
		intro: unknown[];
		walkthrough: unknown[];
	};
	existing[target] = measured.map((m, idx) => ({
		id: m.id,
		number: idx + 1,
		timestamp: fmtMmSs(m.startSec),
		startSec: m.startSec,
		endSec: m.endSec,
		title: m.title,
		summary: m.summary,
		transcript: m.narration,
	}));
	writeFileSync(
		manifestOutPath,
		`${JSON.stringify(existing, null, 2)}\n`,
		"utf-8",
	);
}

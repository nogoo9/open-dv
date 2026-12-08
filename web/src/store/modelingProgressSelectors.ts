import type { RunStreamEvent } from "../api/openapi";

export interface ModelingProgressState {
	runId: string | null;
	activePhase: string | null;
	lastStageId: string | null;
	lastStageLabel: string | null;
	lastStatus: string | null;
	attempt: number;
	energyE: number | null;
}

export interface Step6BatchAnalysis {
	needsRunRefresh: boolean;
	needsGuidedView: boolean;
	holdCp: boolean;
}

const STEP6_TERMINAL_OR_HOLD_STATUSES = new Set([
	"HOLD_CHECKPOINTED",
	"UNCERTIFIED_DRAFT",
	"COMPLETED",
	"FAILED",
	"CERTIFIED",
	"CERTIFIED_FAST",
]);

function extractStep6Phase(payload: Record<string, unknown>): string | null {
	if (typeof payload.phase === "string" && payload.phase.length > 0) {
		return payload.phase;
	}
	if (typeof payload.stage_id === "string" && payload.stage_id.length > 0) {
		return payload.stage_id;
	}
	return null;
}

/** Fold Step 6 STAGE_UPDATE events into Phase 1 Zustand modeling state. */
export function foldModelingBatch(
	prev: ModelingProgressState | null,
	runId: string,
	events: readonly RunStreamEvent[],
): ModelingProgressState | null {
	let cur = prev;
	for (const ev of events) {
		if (ev.event_type !== "STAGE_UPDATE") continue;
		const p = ev.payload;
		if (typeof p !== "object" || p === null) continue;
		const rec = p as Record<string, unknown>;
		const targetRunId = ev.run_id || runId;
		const base = cur !== null && cur.runId === targetRunId ? cur : null;
		const nextPhase = extractStep6Phase(rec);
		cur = {
			runId: targetRunId,
			activePhase: nextPhase ?? (base ? base.activePhase : null),
			lastStageId:
				typeof rec.stage_id === "string" && rec.stage_id.length > 0
					? rec.stage_id
					: (base?.lastStageId ?? null),
			lastStageLabel:
				typeof rec.stage === "string" && rec.stage.length > 0
					? rec.stage
					: (base?.lastStageLabel ?? null),
			lastStatus:
				typeof rec.status === "string" && rec.status.length > 0
					? rec.status
					: (base?.lastStatus ?? null),
			attempt:
				typeof rec.attempt === "number" ? rec.attempt : (base?.attempt ?? 0),
			energyE:
				typeof rec.energy_e === "number"
					? rec.energy_e
					: (base?.energyE ?? null),
		};
	}
	return cur;
}

/** Gate Step 6 run refresh and guided-view fetches on phase/hold/terminal transitions. */
export function analyzeStep6Batch(
	prevProgress: ModelingProgressState | null,
	runId: string,
	fallbackPhase: string | null,
	batch: readonly RunStreamEvent[],
): Step6BatchAnalysis {
	let prevPhase: string | null =
		prevProgress?.runId === runId ? prevProgress.activePhase : fallbackPhase;
	let needsRunRefresh = false;
	let needsGuidedView = false;
	let holdCp = false;

	for (const ev of batch) {
		if (ev.event_type === "HOLD_CHECKPOINTED") {
			holdCp = true;
			needsRunRefresh = true;
			needsGuidedView = true;
		} else if (
			ev.event_type === "RUN_COMPLETED" ||
			ev.event_type === "RUN_FAILED"
		) {
			needsRunRefresh = true;
		} else if (ev.event_type === "STAGE_UPDATE") {
			const p = ev.payload;
			if (typeof p === "object" && p !== null) {
				const rec = p as Record<string, unknown>;
				const nextPhase = extractStep6Phase(rec);
				if (nextPhase !== null && nextPhase !== prevPhase) {
					prevPhase = nextPhase;
					needsRunRefresh = true;
				}
				if (
					typeof rec.status === "string" &&
					STEP6_TERMINAL_OR_HOLD_STATUSES.has(rec.status)
				) {
					needsRunRefresh = true;
					if (rec.status === "HOLD_CHECKPOINTED") {
						holdCp = true;
						needsGuidedView = true;
					} else if (rec.status === "UNCERTIFIED_DRAFT") {
						needsGuidedView = true;
					}
				}
			}
		}
	}

	return { needsRunRefresh, needsGuidedView, holdCp };
}

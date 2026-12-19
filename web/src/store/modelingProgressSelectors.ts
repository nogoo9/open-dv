import type {
	DeltaSynthesisPlan,
	ModelingItemKind,
	ModelingProgressPayload,
	RunStreamEvent,
} from "../api/openapi";

export const MODELING_RECENT_ITEMS_CAP = 200;
const ENERGY_HISTORY_CAP = 32;

const MODELING_PHASES = new Set<string>([
	"survey",
	"synthesis",
	"l1_codemods",
	"gates",
	"v7_critic",
	"v8_horizon",
	"certify",
]);

const MODELING_ITEM_KINDS = new Set<string>([
	"shard",
	"codemod",
	"gate",
	"critic",
	"attempt",
	"advisory",
]);

export interface ModelingProgressState {
	runId: string | null;
	activePhase: string | null;
	lastStageId: string | null;
	lastStageLabel: string | null;
	lastStatus: string | null;
	attempt: number;
	energyE: number | null;
	maxAttempts?: number;
	itemKind?: ModelingItemKind | null;
	itemLabel?: string;
	completed?: number;
	total?: number;
	v1V6FailCount?: number | null;
	v6bFailCount?: number | null;
	v7Score?: number | null;
	hubCount?: number;
	linkCount?: number;
	satCount?: number;
	turnsUsed?: number;
	tokensUsed?: number;
	decisionOverflowDropped?: number;
	droppedDecisionIds?: string[];
	deltaSynthesisPlan?: DeltaSynthesisPlan | null;
	energyHistory?: number[];
	recentItems?: string[];
	overflowCount?: number;
	refreshPreviewTick?: number;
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

export function isModelingProgressPayload(
	payload: unknown,
): payload is ModelingProgressPayload {
	if (typeof payload !== "object" || payload === null) return false;
	const rec = payload as Record<string, unknown>;
	return (
		typeof rec.phase === "string" &&
		MODELING_PHASES.has(rec.phase) &&
		typeof rec.item_kind === "string" &&
		MODELING_ITEM_KINDS.has(rec.item_kind) &&
		typeof rec.stage_id === "string" &&
		!("status" in rec)
	);
}

export function hasRefreshPreviewSignal(
	batch: readonly RunStreamEvent[],
): boolean {
	return batch.some(
		(ev) =>
			ev.event_type === "STAGE_UPDATE" &&
			isModelingProgressPayload(ev.payload) &&
			ev.payload.refresh_preview === true,
	);
}

function extractStep6Phase(payload: Record<string, unknown>): string | null {
	if (typeof payload.phase === "string" && payload.phase.length > 0) {
		return payload.phase;
	}
	if (typeof payload.stage_id === "string" && payload.stage_id.length > 0) {
		return payload.stage_id;
	}
	return null;
}

function appendEnergyHistory(
	prev: readonly number[],
	nextEnergy: number | null,
): number[] {
	if (typeof nextEnergy !== "number") return [...prev];
	if (prev.at(-1) === nextEnergy) return [...prev];
	const merged = [...prev, nextEnergy];
	return merged.length > ENERGY_HISTORY_CAP
		? merged.slice(-ENERGY_HISTORY_CAP)
		: merged;
}

function reduceModelingTelemetry(
	base: ModelingProgressState | null,
	runId: string,
	payload: ModelingProgressPayload,
): ModelingProgressState {
	const baseItems = base?.recentItems ?? [];
	const baseOverflow = base?.overflowCount ?? 0;
	const incoming = Array.isArray(payload.recent_items)
		? payload.recent_items.filter(
				(x): x is string => typeof x === "string" && x.length > 0,
			)
		: [];
	const merged = incoming.length ? [...baseItems, ...incoming] : baseItems;
	const overflow = Math.max(0, merged.length - MODELING_RECENT_ITEMS_CAP);
	const recentItems =
		overflow > 0 ? merged.slice(-MODELING_RECENT_ITEMS_CAP) : merged;

	const payloadEnergy =
		typeof payload.energy_e === "number" ? payload.energy_e : null;
	const hasCounts =
		payload.hub_count + payload.link_count + payload.sat_count > 0 ||
		base?.hubCount === undefined;

	return {
		runId,
		activePhase: payload.phase,
		lastStageId: payload.stage_id,
		lastStageLabel:
			typeof payload.stage === "string" && payload.stage.length > 0
				? payload.stage
				: (base?.lastStageLabel ?? null),
		lastStatus: base?.lastStatus ?? null,
		attempt:
			typeof payload.attempt === "number"
				? payload.attempt
				: (base?.attempt ?? 0),
		energyE: payloadEnergy ?? base?.energyE ?? null,
		maxAttempts:
			typeof payload.max_attempts === "number"
				? payload.max_attempts
				: (base?.maxAttempts ?? 1),
		itemKind: payload.item_kind,
		itemLabel: typeof payload.item_label === "string" ? payload.item_label : "",
		completed: typeof payload.completed === "number" ? payload.completed : 0,
		total: typeof payload.total === "number" ? payload.total : 0,
		v1V6FailCount:
			typeof payload.v1_v6_fail_count === "number"
				? payload.v1_v6_fail_count
				: (base?.v1V6FailCount ?? null),
		v6bFailCount:
			typeof payload.v6b_fail_count === "number"
				? payload.v6b_fail_count
				: (base?.v6bFailCount ?? null),
		v7Score:
			typeof payload.v7_score === "number"
				? payload.v7_score
				: (base?.v7Score ?? null),
		hubCount: hasCounts ? payload.hub_count : (base?.hubCount ?? 0),
		linkCount: hasCounts ? payload.link_count : (base?.linkCount ?? 0),
		satCount: hasCounts ? payload.sat_count : (base?.satCount ?? 0),
		turnsUsed: Math.max(
			base?.turnsUsed ?? 0,
			typeof payload.turns_used === "number" ? payload.turns_used : 0,
		),
		tokensUsed: Math.max(
			base?.tokensUsed ?? 0,
			typeof payload.tokens_used === "number" ? payload.tokens_used : 0,
		),
		decisionOverflowDropped: Math.max(
			base?.decisionOverflowDropped ?? 0,
			typeof payload.decision_overflow_dropped === "number"
				? payload.decision_overflow_dropped
				: 0,
		),
		droppedDecisionIds: Array.isArray(payload.dropped_decision_ids)
			? payload.dropped_decision_ids.filter(
					(id): id is string => typeof id === "string",
				)
			: (base?.droppedDecisionIds ?? []),
		deltaSynthesisPlan:
			payload.delta_synthesis_plan !== undefined
				? payload.delta_synthesis_plan
				: (base?.deltaSynthesisPlan ?? null),
		energyHistory: appendEnergyHistory(
			base?.energyHistory ?? [],
			payloadEnergy,
		),
		recentItems,
		overflowCount: baseOverflow + overflow,
		refreshPreviewTick:
			(base?.refreshPreviewTick ?? 0) +
			(payload.refresh_preview === true ? 1 : 0),
	};
}

/** Fold Step 6 STAGE_UPDATE events into Zustand modeling progress state. */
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
		const targetRunId = ev.run_id || runId;
		const base = cur !== null && cur.runId === targetRunId ? cur : null;
		if (isModelingProgressPayload(p)) {
			cur = reduceModelingTelemetry(base, targetRunId, p);
			continue;
		}
		const rec = p as Record<string, unknown>;
		const nextPhase = extractStep6Phase(rec);
		const core: ModelingProgressState = {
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
		cur = base && base.maxAttempts !== undefined ? { ...base, ...core } : core;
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

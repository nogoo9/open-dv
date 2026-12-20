import type { DiscoveryProgressPayload, RunStreamEvent } from "../api/openapi";
import {
	GUIDE_TABS,
	type GuideTab,
	resolveGuideTabFromRoute,
} from "./guideTabs";

export type WorkspaceStage = "setup" | "concepts" | "vault" | "export";
export { GUIDE_TABS, type GuideTab };
export type DrawerKind = "runs" | "settings" | null;

export interface ParsedRoute {
	kind:
		| "home"
		| "guide"
		| "hub"
		| "stage"
		| "step"
		| "explorer"
		| "runs"
		| "settings";
	projectId: string | null;
	stage: WorkspaceStage | null;
	guideTab: GuideTab | null;
	step: number | null;
	runId: string | null;
	normalizedUrl: string;
	redirectedFromLegacy?: boolean;
	bareLegacyTarget?: WorkspaceStage | null;
	query: URLSearchParams;
}

export const MILESTONE_EVENT_TYPES = new Set([
	"STAGE_UPDATE",
	"ATTEMPT_SNAPSHOT",
	"HOLD_CHECKPOINTED",
	"RUN_COMPLETED",
	"RUN_FAILED",
]);

export function mapLegacyStepToStage(
	step: number,
	query: URLSearchParams,
): { stage: WorkspaceStage; query: URLSearchParams } {
	const next = new URLSearchParams(query);
	if (step <= 3) return { stage: "setup", query: next };
	if (step === 4 || step === 5) {
		if (step === 4 && !next.has("tab")) next.set("tab", "explorer");
		if (step === 5 && !next.has("tab")) {
			const mode = next.get("mode");
			next.set("tab", mode === "2" ? "graph" : "explorer");
		}
		return { stage: "concepts", query: next };
	}
	if (step === 6) {
		if (!next.has("tab")) next.set("tab", "model");
		return { stage: "vault", query: next };
	}
	return { stage: "export", query: next };
}

export function normalizeGuideRoute(
	cleanPath: string,
	query: URLSearchParams,
): ParsedRoute {
	const next = new URLSearchParams(query);
	const tab = resolveGuideTabFromRoute(cleanPath, next.get("tab"));
	next.set("tab", tab);
	const qs = next.toString();
	return {
		kind: "guide",
		projectId: null,
		stage: null,
		guideTab: tab,
		step: null,
		runId: null,
		normalizedUrl: `/guide${qs ? `?${qs}` : ""}`,
		query: next,
	};
}

export function parseWorkspaceRoute(
	pathname: string,
	search = "",
): ParsedRoute {
	const raw = search.startsWith("?") ? search.slice(1) : search;
	const query = new URLSearchParams(raw);
	const clean = pathname.replace(/\/+$/, "") || "/";
	const qs = raw ? `?${raw}` : "";

	if (clean === "/guide" || GUIDE_TABS.some((t) => clean === t.path)) {
		return normalizeGuideRoute(clean, query);
	}
	if (clean === "/settings") {
		return {
			kind: "settings",
			projectId: null,
			stage: null,
			guideTab: null,
			step: null,
			runId: null,
			normalizedUrl: `/settings${qs}`,
			query,
		};
	}

	const mProj = /^\/projects\/([^/]+)$/.exec(clean);
	if (mProj?.[1]) {
		const pid = decodeURIComponent(mProj[1]);
		return {
			kind: "hub",
			projectId: pid,
			stage: null,
			guideTab: null,
			step: null,
			runId: null,
			normalizedUrl: `/projects/${encodeURIComponent(pid)}${qs}`,
			query,
		};
	}

	const mStage = /^\/projects\/([^/]+)\/(setup|concepts|vault|export)$/.exec(
		clean,
	);
	if (mStage?.[1] && mStage[2]) {
		const pid = decodeURIComponent(mStage[1]);
		const stage = mStage[2] as WorkspaceStage;
		return {
			kind: "stage",
			projectId: pid,
			stage,
			guideTab: null,
			step: null,
			runId: null,
			normalizedUrl: `/projects/${encodeURIComponent(pid)}/${stage}${qs}`,
			query,
		};
	}

	const mStep = /^\/projects\/([^/]+)\/step\/([1-7])$/.exec(clean);
	if (mStep?.[1] && mStep[2]) {
		const pid = decodeURIComponent(mStep[1]);
		const stepNum = Number.parseInt(mStep[2], 10);
		const mapped = mapLegacyStepToStage(stepNum, query);
		const mqs = mapped.query.toString();
		return {
			kind: "stage",
			projectId: pid,
			stage: mapped.stage,
			guideTab: null,
			step: null,
			runId: null,
			redirectedFromLegacy: true,
			normalizedUrl: `/projects/${encodeURIComponent(pid)}/${mapped.stage}${mqs ? `?${mqs}` : ""}`,
			query: mapped.query,
		};
	}

	const mExp = /^\/projects\/([^/]+)\/explorer$/.exec(clean);
	if (mExp?.[1]) {
		const pid = decodeURIComponent(mExp[1]);
		const next = new URLSearchParams(query);
		if (!next.has("tab")) next.set("tab", "model");
		const mqs = next.toString();
		return {
			kind: "stage",
			projectId: pid,
			stage: "vault",
			guideTab: null,
			step: null,
			runId: null,
			redirectedFromLegacy: true,
			normalizedUrl: `/projects/${encodeURIComponent(pid)}/vault${mqs ? `?${mqs}` : ""}`,
			query: next,
		};
	}

	const mRun = /^\/projects\/([^/]+)\/runs(?:\/([^/]+))?$/.exec(clean);
	if (mRun?.[1]) {
		const pid = decodeURIComponent(mRun[1]);
		const rid = mRun[2] ? decodeURIComponent(mRun[2]) : null;
		const base = `/projects/${encodeURIComponent(pid)}/runs${rid ? `/${encodeURIComponent(rid)}` : ""}`;
		return {
			kind: "runs",
			projectId: pid,
			stage: null,
			guideTab: null,
			step: null,
			runId: rid,
			normalizedUrl: `${base}${qs}`,
			query,
		};
	}

	const mBareStep = /^\/step\/([1-7])$/.exec(clean);
	if (mBareStep?.[1]) {
		const stepNum = Number.parseInt(mBareStep[1], 10);
		const mapped = mapLegacyStepToStage(stepNum, query);
		return {
			kind: "home",
			projectId: null,
			stage: null,
			guideTab: null,
			step: null,
			runId: null,
			redirectedFromLegacy: true,
			bareLegacyTarget: mapped.stage,
			normalizedUrl: "/",
			query: mapped.query,
		};
	}
	if (clean === "/explorer") {
		const next = new URLSearchParams(query);
		if (!next.has("tab")) next.set("tab", "model");
		return {
			kind: "home",
			projectId: null,
			stage: null,
			guideTab: null,
			step: null,
			runId: null,
			redirectedFromLegacy: true,
			bareLegacyTarget: "vault",
			normalizedUrl: "/",
			query: next,
		};
	}

	return {
		kind: "home",
		projectId: null,
		stage: null,
		guideTab: null,
		step: null,
		runId: null,
		normalizedUrl: clean === "/" ? `/${qs}` : "/",
		query: clean === "/" ? query : new URLSearchParams(),
	};
}

export function buildWorkspaceSwitcherUrl(
	currentUrl: string,
	newId: string,
): string {
	const u = new URL(currentUrl, "http://localhost");
	const r = parseWorkspaceRoute(u.pathname, u.search);
	const enc = encodeURIComponent(newId);
	if (r.kind === "settings") return r.normalizedUrl;
	if (r.kind === "stage" && r.stage) {
		const nq = new URLSearchParams(r.query);
		nq.delete("run_id");
		const qs = nq.toString();
		return `/projects/${enc}/${r.stage}${qs ? `?${qs}` : ""}`;
	}
	if (r.kind === "runs") return `/projects/${enc}/runs`;
	return `/projects/${enc}`;
}

export function isGuideTransition(fromUrl: string, toUrl: string): boolean {
	const a = parseWorkspaceRoute(
		new URL(fromUrl, "http://localhost").pathname,
		new URL(fromUrl, "http://localhost").search,
	);
	const b = parseWorkspaceRoute(
		new URL(toUrl, "http://localhost").pathname,
		new URL(toUrl, "http://localhost").search,
	);
	return a.kind === "guide" || b.kind === "guide";
}

export const MILESTONE_CAP = 120;
export const DISCOVERY_RECENT_ITEMS_CAP = 200;

export interface DiscoveryProgressState {
	runId: string | null;
	activePhase: string | null;
	itemKind: string | null;
	itemLabel: string;
	completed: number;
	total: number;
	extractedTermsCount: number;
	stagedConceptsCount: number;
	recentItems: string[];
	overflowCount: number;
	enrichmentRetrievalMetrics: Record<string, number | string[]> | null;
}

const DISCOVERY_PHASES = new Set<string>([
	"phase_a_glossary",
	"steward_glossary_gate",
	"document_scan",
	"phase_b_grounding",
	"phase_b_reranking",
	"phase_b_discovery",
	"phase_b_doc_enrichment",
	"review_commit",
]);

const DISCOVERY_ITEM_KINDS = new Set<string>([
	"shard",
	"table",
	"document",
	"batch",
	"concept",
]);

export function isDiscoveryProgressPayload(
	payload: unknown,
): payload is DiscoveryProgressPayload {
	if (typeof payload !== "object" || payload === null) return false;
	const rec = payload as Record<string, unknown>;
	return (
		typeof rec.phase === "string" &&
		DISCOVERY_PHASES.has(rec.phase) &&
		typeof rec.item_kind === "string" &&
		DISCOVERY_ITEM_KINDS.has(rec.item_kind)
	);
}

export function isTelemetryOnlyStageUpdate(ev: RunStreamEvent): boolean {
	return (
		ev.event_type === "STAGE_UPDATE" &&
		typeof ev.payload === "object" &&
		ev.payload !== null &&
		"item_kind" in ev.payload &&
		!("status" in ev.payload)
	);
}

export function reduceDiscoveryProgress(
	prev: DiscoveryProgressState | null,
	runId: string,
	payload: DiscoveryProgressPayload,
): DiscoveryProgressState {
	const sameRun = prev !== null && prev.runId === runId;
	const baseItems = sameRun ? prev.recentItems : [];
	const baseOverflow = sameRun ? prev.overflowCount : 0;
	const seen = new Set(baseItems);
	const incoming: string[] = [];
	if (Array.isArray(payload.recent_items)) {
		for (const x of payload.recent_items) {
			if (typeof x === "string" && x.length > 0 && !seen.has(x)) {
				seen.add(x);
				incoming.push(x);
			}
		}
	}
	const merged = incoming.length ? [...baseItems, ...incoming] : baseItems;
	const overflow = Math.max(0, merged.length - DISCOVERY_RECENT_ITEMS_CAP);
	const recentItems =
		overflow > 0 ? merged.slice(-DISCOVERY_RECENT_ITEMS_CAP) : merged;
	return {
		runId,
		activePhase: typeof payload.phase === "string" ? payload.phase : null,
		itemKind: payload.item_kind,
		itemLabel: typeof payload.item_label === "string" ? payload.item_label : "",
		completed: typeof payload.completed === "number" ? payload.completed : 0,
		total: typeof payload.total === "number" ? payload.total : 0,
		extractedTermsCount:
			typeof payload.extracted_terms_count === "number"
				? payload.extracted_terms_count
				: 0,
		stagedConceptsCount:
			typeof payload.staged_concepts_count === "number"
				? payload.staged_concepts_count
				: 0,
		recentItems,
		overflowCount: baseOverflow + overflow,
		enrichmentRetrievalMetrics:
			payload.enrichment_retrieval_metrics ??
			(sameRun ? prev.enrichmentRetrievalMetrics : null),
	};
}

export function foldDiscoveryBatch(
	prev: DiscoveryProgressState | null,
	runId: string,
	events: readonly RunStreamEvent[],
): DiscoveryProgressState | null {
	let cur = prev;
	for (const ev of events) {
		if (
			ev.event_type === "STAGE_UPDATE" &&
			isDiscoveryProgressPayload(ev.payload)
		) {
			cur = reduceDiscoveryProgress(cur, ev.run_id || runId, ev.payload);
		}
	}
	return cur;
}

export function analyzeStep4Batch(
	prevProgress: DiscoveryProgressState | null,
	runId: string,
	fallbackPhase: string | null,
	batch: readonly RunStreamEvent[],
): { shouldGetRun: boolean; refreshExplorer: boolean; holdCp: boolean } {
	let prevPhase: string | null =
		prevProgress?.runId === runId ? prevProgress.activePhase : fallbackPhase;
	let shouldGetRun = false;
	let refreshExplorer = false;
	let holdCp = false;

	for (const ev of batch) {
		if (ev.event_type === "HOLD_CHECKPOINTED") {
			holdCp = true;
			shouldGetRun = true;
		} else if (
			ev.event_type === "RUN_COMPLETED" ||
			ev.event_type === "RUN_FAILED"
		) {
			shouldGetRun = true;
		} else if (ev.event_type === "STAGE_UPDATE") {
			const p = ev.payload;
			if (isDiscoveryProgressPayload(p)) {
				if (p.refresh_explorer === true) refreshExplorer = true;
				if (p.phase !== prevPhase) {
					prevPhase = p.phase;
					shouldGetRun = true;
				}
			} else if (
				typeof p === "object" &&
				p !== null &&
				"phase" in p &&
				typeof p.phase === "string" &&
				p.phase !== prevPhase
			) {
				prevPhase = p.phase;
				shouldGetRun = true;
			}
			if (
				typeof p === "object" &&
				p !== null &&
				"status" in p &&
				(p.status === "HOLD_CHECKPOINTED" ||
					p.status === "COMPLETED" ||
					p.status === "FAILED" ||
					p.status === "UNCERTIFIED_DRAFT")
			) {
				shouldGetRun = true;
				if (p.status === "HOLD_CHECKPOINTED") holdCp = true;
			}
		}
	}
	return { shouldGetRun, refreshExplorer, holdCp };
}

export function mergeMilestoneEvents(
	prev: RunStreamEvent[],
	incoming: RunStreamEvent[],
): RunStreamEvent[] {
	const relevant = incoming.filter(
		(e) =>
			MILESTONE_EVENT_TYPES.has(e.event_type) && !isTelemetryOnlyStageUpdate(e),
	);
	if (!relevant.length) return prev;
	const seen = new Set(prev.map((e) => `${e.run_id}:${e.seq}`));
	const next = [...prev];
	for (const ev of relevant) {
		const key = `${ev.run_id}:${ev.seq}`;
		if (!seen.has(key)) {
			seen.add(key);
			next.push(ev);
		}
	}
	next.sort((a, b) => a.seq - b.seq);
	return next.length > MILESTONE_CAP ? next.slice(-MILESTONE_CAP) : next;
}

export function estimateTokenCount(text: string): number {
	const trimmed = text.trim();
	if (!trimmed) return 0;
	return trimmed.split(/\s+/).length;
}

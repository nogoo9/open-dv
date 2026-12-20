import { afterEach, describe, expect, test } from "bun:test";
import { Window } from "happy-dom";

const win = new Window({ url: "http://127.0.0.1:8420/" });
class StubResizeObserver {
	observe() {}
	unobserve() {}
	disconnect() {}
}
const stubRaf = (cb: FrameRequestCallback) =>
	setTimeout(() => cb(Date.now()), 0) as unknown as number;
const stubCaf = (id: number) => clearTimeout(id);
Object.assign(win, {
	ResizeObserver: StubResizeObserver,
	requestAnimationFrame: stubRaf,
	cancelAnimationFrame: stubCaf,
});
Object.assign(globalThis, {
	window: win,
	document: win.document,
	navigator: win.navigator,
	location: win.location,
	history: win.history,
	HTMLElement: win.HTMLElement,
	Element: win.Element,
	Node: win.Node,
	Event: win.Event,
	CustomEvent: win.CustomEvent,
	MouseEvent: win.MouseEvent,
	KeyboardEvent: win.KeyboardEvent,
	HTMLDialogElement: win.HTMLDialogElement,
	PopStateEvent: win.PopStateEvent,
	ResizeObserver: StubResizeObserver,
	requestAnimationFrame: stubRaf,
	cancelAnimationFrame: stubCaf,
});
if (typeof win.HTMLDialogElement !== "undefined") {
	const proto = win.HTMLDialogElement.prototype as unknown as {
		open: boolean;
		showModal?: () => void;
		close?: () => void;
	};
	proto.showModal ??= function (this: {
		setAttribute: (k: string, v: string) => void;
		open: boolean;
	}) {
		this.open = true;
		this.setAttribute("open", "");
	};
	proto.close ??= function (this: {
		removeAttribute: (k: string) => void;
		open: boolean;
	}) {
		this.open = false;
		this.removeAttribute("open");
	};
}

const { createElement } = await import("react");
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const { api } = await import("../src/api/client");
const {
	MODELING_RECENT_ITEMS_CAP,
	analyzeStep6Batch,
	foldModelingBatch,
	hasRefreshPreviewSignal,
	isModelingProgressPayload,
} = await import("../src/store/modelingProgressSelectors");
const { createHydrateRunReset } = await import("../src/store/runActions");
const { isDiscoveryProgressPayload, isTelemetryOnlyStageUpdate } = await import(
	"../src/store/visibilitySelectors"
);
const { mergeSseEvents, useProjectStore } = await import(
	"../src/store/projectStore"
);
const { LiveModelingProgressPanel } = await import(
	"../src/components/LiveModelingProgressPanel"
);
const { MilestoneNarratorBar } = await import(
	"../src/components/MilestoneNarratorBar"
);
const { VaultRunPreviewView } = await import(
	"../src/components/VaultRunPreviewView"
);
const { VaultModelPage } = await import("../src/pages/VaultModelPage");

import type {
	GuidedDecisionCard as GuidedDecisionCardDTO,
	GuidedRunView,
	ModelingProgressPayload,
	ProjectState,
	RunStateResp,
	RunStreamEvent,
	VaultRunPreviewResp,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "p-s3",
	domain_namespace: "asset_management",
	active_ontology_rev_id: "ont-1.0.0",
	open_wave_id: "wave-1",
	latest_sealed_wave_id: null,
	active_vault_ir_rev_id: null,
	has_active_lease: false,
	source_count: 1,
	table_count: 2,
	created_at: "2026-12-01T00:00:00Z",
	updated_at: "2026-12-01T00:00:00Z",
	settings_snapshot: {
		harness_provider: "agy",
		cegar_policy: "balanced",
		v7_critic_tier: "FRONTIER_CRITIC",
		dbt_sql_dialect: "duckdb",
		discovery_mode: "incremental_new",
		domain_mode: "fibo",
		secret_precedence: "store_first",
		proving_sample_rows: 200,
		real_row_proving: true,
		max_turns: null,
		max_tokens: null,
		timeout_seconds: null,
		auto_approve_ocr: false,
	},
	...over,
});

const mkRun = (over: Partial<RunStateResp> = {}): RunStateResp => ({
	run_id: "run6-1",
	project_id: "p-s3",
	step: "step6",
	status: "RUNNING",
	phase: "S6-02",
	attempt: 1,
	last_seq: 4,
	budget_turns_used: 2,
	budget_tokens_used: 8000,
	elapsed_seconds: 12,
	effective_max_turns: 30,
	effective_max_tokens: 400_000,
	effective_timeout_seconds: 900,
	policy: "balanced",
	pending_questions: [],
	...over,
});

const mkEv = (over: Partial<RunStreamEvent> = {}): RunStreamEvent => ({
	run_id: "run6-1",
	seq: 1,
	step: "step6",
	event_type: "STAGE_UPDATE",
	ts: "2026-12-01T00:00:01Z",
	payload: { stage_id: "S6-02", attempt: 1, status: "RUNNING" },
	...over,
});

const mkCard = (
	card_id: string,
	source_step: GuidedDecisionCardDTO["source_step"],
	title: string,
	optId: string,
	optLabel: string,
): GuidedDecisionCardDTO => ({
	card_id,
	source_step,
	title,
	plain_summary: `${title} summary.`,
	why_it_matters: `${title} rationale.`,
	lock_in_option_label: optLabel,
	flexible_option_label: "Flexible",
	recommended_option_id: optId,
	is_non_waivable_conflict: false,
	sample_evidence: [],
	options: [
		{
			option_id: optId,
			label: optLabel,
			description: `${optLabel} description.`,
			implications: "Balanced.",
		},
	],
});

const mkGuidedView = (over: Partial<GuidedRunView> = {}): GuidedRunView => ({
	headline: "Review Vault Choices",
	milestone_index: 2,
	steps_summary: ["1. Scope", "2. Blueprint", "3. Review", "4. Build"],
	ontology_rev_id: "ont-1.0.0",
	policy: "balanced",
	step4_run_id: null,
	entities: [],
	explainers: {},
	decision_cards: [
		mkCard("hq-1", "step6_hold", "Confirm Account Key", "opt-a", "Keep scoped"),
		mkCard("hz-1", "step6_horizon", "Horizon Scope", "opt-hz", "Scoped"),
		mkCard(
			"v6b-1",
			"step6_v6b",
			"Split High-Volatility Satellite",
			"refactor",
			"Refactor",
		),
	],
	v6b_waiver_targets: {
		"v6b-1": {
			waiver_id: "WAIV-1",
			rule_id: "DV-AP-005",
			entity_name: "sat_acct",
		},
	},
	readiness_brief: {
		wave_number: 1,
		certification_label: "UNCERTIFIED",
		confidence_summary: "Waiting for steward choice.",
		plain_highlights: [],
		watchlist: [],
		blocked_reasons: [],
	},
	technical_drawer: { v7_score: 88, diagnostic_codes: [] },
	...over,
});

const mkModelingPayload = (
	over: Partial<ModelingProgressPayload> = {},
): ModelingProgressPayload => ({
	phase: "gates",
	stage: "Running V1-V6 correctness checks (Attempt 1)",
	stage_id: "S6-04",
	attempt: 1,
	max_attempts: 4,
	item_kind: "gate",
	item_label: "V1-V6",
	completed: 1,
	total: 1,
	energy_e: 24,
	v1_v6_fail_count: 3,
	v6b_fail_count: 2,
	v7_score: null,
	hub_count: 2,
	link_count: 1,
	sat_count: 4,
	recent_items: ["Checked hub_account"],
	turns_used: 3,
	tokens_used: 12_000,
	decision_overflow_dropped: 0,
	delta_synthesis_plan: null,
	refresh_preview: true,
	...over,
});

const mkPreview = (
	over: Partial<VaultRunPreviewResp> = {},
): VaultRunPreviewResp => ({
	is_preview: true,
	run_id: "run6-1",
	attempt: 2,
	max_attempts: 4,
	energy_e: 6,
	v1_v6_fail_count: 1,
	v6b_fail_count: 2,
	v7_score: 91,
	zone_counts: { Z0: 1, Z1: 1, Z2: 2, Z3: 0, Z4: 1 },
	entities: [
		{
			entity_name: "hub_account",
			zone: "Z2",
			dv_role: "hub",
			col_count: 4,
			deg_in: 1,
			is_pii: false,
			is_planned_concept: false,
			plain_summary: "Account hub",
			parent_or_hub: null,
			wave_tag: null,
		},
		{
			entity_name: "sat_account_pii",
			zone: "Z2",
			dv_role: "sat_pii",
			col_count: 3,
			deg_in: 1,
			is_pii: true,
			is_planned_concept: false,
			plain_summary: "PII satellite",
			parent_or_hub: "hub_account",
			wave_tag: null,
		},
	],
	page: { total: 2, limit: 50, offset: 0, has_more: false },
	lineage: {
		focus_entity: "hub_account",
		total_nodes: 3,
		truncated: false,
		nodes: [
			{
				node_id: "src:accounts",
				label: "accounts",
				layer: "source",
				dv_role: "bronze",
				is_focus: false,
			},
			{
				node_id: "concept:Account",
				label: "Account",
				layer: "concept",
				dv_role: null,
				is_focus: false,
			},
			{
				node_id: "dv:hub_account",
				label: "hub_account",
				layer: "Z2",
				dv_role: "hub",
				is_focus: true,
			},
		],
		edges: [
			{
				edge_id: "e1",
				source_node_id: "src:accounts",
				target_node_id: "concept:Account",
				match_confidence: "exact_column",
			},
			{
				edge_id: "e2",
				source_node_id: "concept:Account",
				target_node_id: "dv:hub_account",
				match_confidence: "exact_column",
			},
		],
	},
	...over,
});

const jsonRes = (data: unknown, status = 200) =>
	new Response(JSON.stringify(data), { status });

const sseRes = (body?: string, init?: RequestInit) =>
	new Response(
		new ReadableStream<Uint8Array>({
			start(ctrl) {
				if (body) ctrl.enqueue(new TextEncoder().encode(body));
				init?.signal?.addEventListener("abort", () => {
					try {
						ctrl.close();
					} catch {
						/* closed */
					}
				});
			},
		}),
		{ status: 200, headers: { "Content-Type": "text/event-stream" } },
	);

type FetchRoute = {
	match: (url: string, method: string) => boolean;
	handle: (url: string, init?: RequestInit) => Response | Promise<Response>;
};

const installFetchRouter = (routes: FetchRoute[], seen?: string[]) => {
	globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input);
		const method = init?.method ?? "GET";
		seen?.push(url);
		for (const r of routes) {
			if (r.match(url, method)) return r.handle(url, init);
		}
		return jsonRes({});
	}) as unknown as typeof fetch;
};

function mount(node: React.ReactElement) {
	const container = win.document.createElement("div");
	win.document.body.appendChild(container);
	const root = createRoot(container as unknown as Element);
	flushSync(() => root.render(node));
	return {
		container,
		unmount: () => {
			flushSync(() => root.unmount());
			container.remove();
		},
	};
}

const flush = () => new Promise((r) => setTimeout(r, 15));
const flushUntil = async (pred: () => boolean, timeoutMs = 1500) => {
	const deadline = Date.now() + timeoutMs;
	while (!pred() && Date.now() < deadline) await flush();
};
const findBtn = (
	root: ReturnType<typeof win.document.createElement>,
	txt: string,
) =>
	Array.from(root.querySelectorAll("button")).find((b) =>
		b.textContent?.includes(txt),
	) as unknown as HTMLButtonElement | undefined;

afterEach(() => {
	globalThis.fetch = origFetch;
	useProjectStore.getState().abortRunSse();
	useProjectStore.getState().applyDiscardReset();
	useProjectStore.setState({
		activeProject: null,
		activeStep4Run: null,
		activeStep6Run: null,
		modelingProgress: null,
		guidedView: null,
		sseEvents: [],
		milestoneEvents: [],
		lastReceivedSeq: 0,
		sseDisconnected: false,
		sseActiveRunId: null,
		sseBackfillActive: false,
		liveAnnouncements: { polite: "", assertive: "" },
		pendingNav: null,
		currentUrl: "/",
	});
});

describe("Phase 1 Stage 3 Visibility & Reconnect Controls", () => {
	test("analyzeStep6Batch & foldModelingBatch gate getRun on phase/hold/terminal and flag UNCERTIFIED_DRAFT", () => {
		const sameStageBatch = [
			mkEv({
				seq: 1,
				payload: {
					stage_id: "S6-02",
					stage: "Synthesizing candidate (Attempt 1)",
					attempt: 1,
					energy_e: 12,
					status: "RUNNING",
				},
			}),
			mkEv({
				seq: 2,
				event_type: "ATTEMPT_SNAPSHOT",
				payload: { attempt: 1, energy_e: 12 },
			}),
			mkEv({
				seq: 3,
				payload: {
					stage_id: "S6-02",
					stage: "Synthesizing candidate (Attempt 2)",
					attempt: 2,
					energy_e: 4,
					status: "RUNNING",
				},
			}),
		];
		expect(analyzeStep6Batch(null, "run6-1", "S6-02", sameStageBatch)).toEqual({
			needsRunRefresh: false,
			needsGuidedView: false,
			holdCp: false,
		});
		const folded = foldModelingBatch(null, "run6-1", sameStageBatch);
		expect(folded).toEqual({
			runId: "run6-1",
			activePhase: "S6-02",
			lastStageId: "S6-02",
			lastStageLabel: "Synthesizing candidate (Attempt 2)",
			lastStatus: "RUNNING",
			attempt: 2,
			energyE: 4,
		});
		expect(
			analyzeStep6Batch(folded, "run6-1", "S6-02", [
				mkEv({
					seq: 4,
					payload: {
						stage_id: "S6-03",
						stage: "Running gates",
						status: "RUNNING",
					},
				}),
			]),
		).toEqual({
			needsRunRefresh: true,
			needsGuidedView: false,
			holdCp: false,
		});
		expect(
			analyzeStep6Batch(folded, "run6-1", "S6-02", [
				mkEv({
					seq: 5,
					payload: { stage_id: "S6-02", status: "UNCERTIFIED_DRAFT" },
				}),
			]),
		).toEqual({
			needsRunRefresh: true,
			needsGuidedView: true,
			holdCp: false,
		});
		expect(
			analyzeStep6Batch(folded, "run6-1", "S6-02", [
				mkEv({ seq: 6, event_type: "HOLD_CHECKPOINTED", payload: {} }),
			]),
		).toEqual({
			needsRunRefresh: true,
			needsGuidedView: true,
			holdCp: true,
		});
		expect(
			analyzeStep6Batch(folded, "run6-1", "S6-02", [
				mkEv({ seq: 7, event_type: "RUN_COMPLETED", payload: {} }),
			]).needsRunRefresh,
		).toBe(true);
	});

	test("mergeSseEvents deduplicates by run_id:seq and startRunSse captures prevRunId before clearing sseEvents", async () => {
		const merged = mergeSseEvents(
			[mkEv({ run_id: "run-a", seq: 1 })],
			[mkEv({ run_id: "run-a", seq: 1 }), mkEv({ run_id: "run-b", seq: 1 })],
		);
		expect(merged.events.map((e) => `${e.run_id}:${e.seq}`)).toEqual([
			"run-a:1",
			"run-b:1",
		]);

		let getRunCalls = 0;
		let guidedCalls = 0;
		const sseBody = [
			mkEv({
				run_id: "run-b",
				seq: 1,
				payload: { stage_id: "S6-02", attempt: 1, status: "RUNNING" },
			}),
			mkEv({
				run_id: "run-b",
				seq: 2,
				payload: { stage_id: "S6-02", attempt: 2, status: "RUNNING" },
			}),
			mkEv({
				run_id: "run-b",
				seq: 3,
				payload: { stage_id: "S6-02", status: "UNCERTIFIED_DRAFT" },
			}),
		]
			.map(
				(ev) =>
					`id: ${ev.seq}\nevent: STAGE_UPDATE\ndata: ${JSON.stringify(ev)}\n\n`,
			)
			.join("");

		installFetchRouter([
			{
				match: (u) => u.includes("/runs/run-b/events"),
				handle: (_u, init) => sseRes(sseBody, init),
			},
			{
				match: (u) => u.endsWith("/runs/run-b"),
				handle: () => {
					getRunCalls += 1;
					return jsonRes(
						mkRun({
							run_id: "run-b",
							phase: "S6-02",
							status: "UNCERTIFIED_DRAFT",
						}),
					);
				},
			},
			{
				match: (u) => u.endsWith("/runs/run-b/guided-view"),
				handle: () => {
					guidedCalls += 1;
					return jsonRes(mkGuidedView());
				},
			},
		]);

		useProjectStore.setState({
			activeProject: mkProject(),
			activeStep6Run: mkRun({ run_id: "run-b", phase: "S6-02" }),
			sseActiveRunId: "run-a",
			sseEvents: [mkEv({ run_id: "run-a", seq: 1 })],
			modelingProgress: {
				runId: "run-a",
				activePhase: "S6-02",
				lastStageId: "S6-02",
				lastStageLabel: "Old run",
				lastStatus: "RUNNING",
				attempt: 1,
				energyE: null,
			},
		});

		void useProjectStore.getState().startRunSse("p-s3", "run-b", "step6", {
			backfillLogs: false,
			initialLastSeq: 0,
		});
		await flushUntil(() => useProjectStore.getState().guidedView !== null);

		const st = useProjectStore.getState();
		expect(st.sseActiveRunId).toBe("run-b");
		expect(st.sseEvents.every((e) => e.run_id === "run-b")).toBe(true);
		expect(st.sseEvents.length).toBe(3);
		expect(st.modelingProgress?.runId).toBe("run-b");
		expect(getRunCalls).toBe(1);
		expect(guidedCalls).toBe(1);
	});

	test("hydrateProjectShell enforces dual-run SSE precedence (step6 > step4) and fetches guidedView for paused step6", async () => {
		const urls: string[] = [];
		let runsPayload: RunStateResp[] = [
			mkRun({ run_id: "r4-live", step: "step4", status: "RUNNING" }),
			mkRun({ run_id: "r6-live", step: "step6", status: "RUNNING" }),
		];

		installFetchRouter(
			[
				{
					match: (u) => u.endsWith("/projects/p-s3"),
					handle: () => jsonRes(mkProject()),
				},
				{
					match: (u) =>
						u.endsWith("/sources") || u.endsWith("/evidence/documents/map"),
					handle: () => jsonRes([]),
				},
				{
					match: (u) => u.endsWith("/runs"),
					handle: () => jsonRes(runsPayload),
				},
				{
					match: (u) =>
						u.endsWith("/vault/status") || u.endsWith("/ontology/glossary"),
					handle: () => jsonRes({}, 404),
				},
				{
					match: (u) => u.includes("/guided-view"),
					handle: () => jsonRes(mkGuidedView()),
				},
				{
					match: (u) => u.includes("/logs"),
					handle: () => jsonRes({ events: [], next_since_seq: null }),
				},
				{ match: (u) => u.includes("/events"), handle: () => sseRes() },
			],
			urls,
		);

		await useProjectStore.getState().hydrateProjectShell("p-s3");
		await flushUntil(() =>
			urls.some((u) => u.includes("/runs/r6-live/events")),
		);
		expect(urls.some((u) => u.includes("/runs/r6-live/events"))).toBe(true);
		expect(urls.some((u) => u.includes("/ontology/runs/r4-live/events"))).toBe(
			false,
		);

		urls.length = 0;
		runsPayload = [
			mkRun({ run_id: "r4-live", step: "step4", status: "RUNNING" }),
			mkRun({
				run_id: "r6-paused",
				step: "step6",
				status: "UNCERTIFIED_DRAFT",
			}),
		];
		await useProjectStore.getState().hydrateProjectShell("p-s3");
		await flushUntil(
			() =>
				urls.some((u) => u.includes("/ontology/runs/r4-live/events")) &&
				useProjectStore.getState().guidedView !== null,
		);
		expect(urls.some((u) => u.includes("/ontology/runs/r4-live/events"))).toBe(
			true,
		);
		expect(urls.some((u) => u.includes("/runs/r6-paused/guided-view"))).toBe(
			true,
		);
	});

	test("MilestoneNarratorBar falls back payload.stage -> stage_id -> summary -> message", () => {
		const cases = [
			{
				runId: "r-stage",
				seq: 1,
				payload: {
					stage: "Synthesizing candidate (Attempt 1)",
					stage_id: "S6-02",
				},
				expected: "[STAGE_UPDATE #1] Synthesizing candidate (Attempt 1)",
			},
			{
				runId: "r-hist",
				seq: 2,
				payload: { stage_id: "S6-04" },
				expected: "[STAGE_UPDATE #2] S6-04",
			},
			{
				runId: "r-sum",
				seq: 3,
				payload: { summary: "Legacy summary" },
				expected: "[STAGE_UPDATE #3] Legacy summary",
			},
			{
				runId: "r-msg",
				seq: 4,
				payload: { message: "Fallback message" },
				expected: "[STAGE_UPDATE #4] Fallback message",
			},
		];
		useProjectStore.setState({
			activeProject: mkProject(),
			milestoneEvents: cases.map((c) =>
				mkEv({ run_id: c.runId, seq: c.seq, payload: c.payload }),
			),
		});

		for (const c of cases) {
			const m = mount(
				createElement(MilestoneNarratorBar, {
					projectId: "p-s3",
					step: "step6",
					run: mkRun({ run_id: c.runId }),
				}),
			);
			try {
				expect(m.container.textContent).toContain(c.expected);
			} finally {
				m.unmount();
			}
		}
	});

	test("MilestoneNarratorBar hides stale HOLD_CHECKPOINTED while run is RUNNING", () => {
		useProjectStore.setState({
			activeProject: mkProject(),
			milestoneEvents: [
				mkEv({
					run_id: "r-resume",
					seq: 302,
					event_type: "HOLD_CHECKPOINTED",
					payload: { stage: "Awaiting glossary approval" },
				}),
			],
		});
		const m = mount(
			createElement(MilestoneNarratorBar, {
				projectId: "p-s3",
				step: "step4",
				run: mkRun({ run_id: "r-resume", step: "step4", status: "RUNNING" }),
			}),
		);
		try {
			expect(m.container.textContent).toContain("Resuming run...");
			expect(m.container.textContent).not.toContain("HOLD_CHECKPOINTED");
		} finally {
			m.unmount();
		}
	});

	test("VaultModelPage reconnects SSE on live decision/horizon resume and queues hint without auto-resuming", async () => {
		const seenUrls: string[] = [];
		installFetchRouter(
			[
				{
					match: (u) => u.endsWith("/decisions") || u.endsWith("/horizon"),
					handle: () =>
						jsonRes(mkRun({ run_id: "r6-hold", status: "RUNNING" }), 202),
				},
				{
					match: (u) => u.endsWith("/controls"),
					handle: () =>
						jsonRes(mkRun({ run_id: "r6-hold", status: "HOLD_CHECKPOINTED" })),
				},
				{
					match: (u) => u.endsWith("/guided-view"),
					handle: () => jsonRes(mkGuidedView()),
				},
				{
					match: (u) => u.includes("/logs"),
					handle: () => jsonRes({ events: [], next_since_seq: null }),
				},
				{ match: (u) => u.includes("/events"), handle: () => sseRes() },
			],
			seenUrls,
		);

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-s3/vault?tab=model",
			activeStep6Run: mkRun({ run_id: "r6-hold", status: "HOLD_CHECKPOINTED" }),
			guidedView: mkGuidedView(),
		});

		const m = mount(createElement(VaultModelPage));
		try {
			// Ask AI to Refactor queues hint without auto-resuming
			flushSync(() =>
				findBtn(m.container, "Ask AI to Refactor Instead")?.click(),
			);
			await flushUntil(() =>
				Boolean(m.container.querySelector(".banner-ok")?.textContent),
			);
			expect(m.container.querySelector(".banner-ok")?.textContent).toContain(
				"next resume or rebuild",
			);
			expect(useProjectStore.getState().liveAnnouncements.polite).toContain(
				"next resume or rebuild",
			);
			expect(useProjectStore.getState().activeStep6Run?.status).toBe(
				"HOLD_CHECKPOINTED",
			);
			expect(seenUrls.some((u) => u.includes("/runs/r6-hold/events"))).toBe(
				false,
			);

			// Submit Hold decision returning RUNNING -> restarts step6 SSE with backfill
			flushSync(() => findBtn(m.container, "Submit Choice & Resume")?.click());
			await flushUntil(() =>
				seenUrls.some((u) => u.includes("/runs/r6-hold/events")),
			);
			expect(
				seenUrls.some((u) => u.includes("/runs/r6-hold/logs?since_seq=0")),
			).toBe(true);

			// Reset to HOLD_CHECKPOINTED -> Horizon submit also restarts SSE when RUNNING
			seenUrls.length = 0;
			useProjectStore.getState().abortRunSse();
			useProjectStore.setState({
				activeStep6Run: mkRun({
					run_id: "r6-hold",
					status: "HOLD_CHECKPOINTED",
				}),
			});
			await flushUntil(() =>
				Boolean(
					findBtn(m.container, "Confirm Business Choice & Certify Wave 1"),
				),
			);
			flushSync(() =>
				findBtn(
					m.container,
					"Confirm Business Choice & Certify Wave 1",
				)?.click(),
			);
			await flushUntil(() =>
				seenUrls.some((u) => u.includes("/runs/r6-hold/events")),
			);
			expect(seenUrls.some((u) => u.endsWith("/horizon"))).toBe(true);
		} finally {
			m.unmount();
		}
	});
});

describe("Phase 2 Wave 2C: ModelingProgressPayload, LiveModelingProgressPanel & VaultRunPreviewView", () => {
	test("discriminates Stage 3 vs Step 4 payloads, folds bounded telemetry, and resets modelingProgress", () => {
		const s3ShardPayload = mkModelingPayload({
			phase: "synthesis",
			stage_id: "S6-02",
			item_kind: "shard",
			item_label: "Shard 1/3",
			completed: 1,
			total: 3,
			energy_e: null,
			v1_v6_fail_count: null,
			v6b_fail_count: null,
			refresh_preview: false,
		});
		expect(isModelingProgressPayload(s3ShardPayload)).toBe(true);
		expect(isDiscoveryProgressPayload(s3ShardPayload)).toBe(false);
		expect(
			isTelemetryOnlyStageUpdate(
				mkEv({ payload: s3ShardPayload as unknown as Record<string, unknown> }),
			),
		).toBe(true);

		const step4ShardPayload = {
			phase: "phase_b_discovery",
			stage: "Discovering shard 1",
			item_kind: "shard",
			item_label: "Shard 1",
			completed: 1,
			total: 2,
			extracted_terms_count: 3,
			staged_concepts_count: 1,
			recent_items: ["Account"],
			turns_used: 1,
			tokens_used: 500,
			refresh_explorer: false,
		};
		expect(isDiscoveryProgressPayload(step4ShardPayload)).toBe(true);
		expect(isModelingProgressPayload(step4ShardPayload)).toBe(false);

		const batch: RunStreamEvent[] = [
			mkEv({
				seq: 1,
				payload: mkModelingPayload({
					energy_e: 24,
					attempt: 1,
					refresh_preview: true,
					recent_items: Array.from({ length: 210 }, (_, i) => `item_${i}`),
				}) as unknown as Record<string, unknown>,
			}),
			mkEv({
				seq: 2,
				payload: mkModelingPayload({
					phase: "gates",
					attempt: 2,
					energy_e: 6,
					v1_v6_fail_count: 1,
					v6b_fail_count: 2,
					refresh_preview: true,
					recent_items: ["gate_ok"],
				}) as unknown as Record<string, unknown>,
			}),
			mkEv({
				seq: 3,
				payload: mkModelingPayload({
					phase: "v7_critic",
					stage_id: "S6-04",
					item_kind: "critic",
					item_label: "V7 Semantic Critic",
					attempt: 2,
					energy_e: 0,
					v1_v6_fail_count: 0,
					v6b_fail_count: 1,
					v7_score: 92,
					decision_overflow_dropped: 2,
					refresh_preview: false,
					recent_items: ["v7_pass"],
				}) as unknown as Record<string, unknown>,
			}),
		];

		expect(hasRefreshPreviewSignal(batch)).toBe(true);
		const folded = foldModelingBatch(null, "run6-1", batch);
		expect(folded?.energyHistory).toEqual([24, 6, 0]);
		expect(folded?.recentItems?.length).toBe(MODELING_RECENT_ITEMS_CAP);
		expect(folded?.overflowCount).toBe(12);
		expect(folded?.recentItems?.[0]).toBe("item_12");
		expect(folded?.refreshPreviewTick).toBe(2);
		expect(folded?.v7Score).toBe(92);
		expect(folded?.decisionOverflowDropped).toBe(2);
		expect(createHydrateRunReset().modelingProgress).toBeNull();
	});

	test("api.getVaultRunPreview passes zone, q, limit, offset, and focus_entity", async () => {
		const seenUrls: string[] = [];
		installFetchRouter(
			[{ match: () => true, handle: () => jsonRes(mkPreview()) }],
			seenUrls,
		);

		const res = await api.getVaultRunPreview("p-s3", "run6-1", {
			zone: "Z2",
			q: "acct",
			limit: 25,
			offset: 50,
			focusEntity: "hub_account",
		});
		expect(res.is_preview).toBe(true);
		for (const part of [
			"/api/v1/projects/p-s3/runs/run6-1/preview",
			"zone=Z2",
			"q=acct",
			"limit=25",
			"offset=50",
			"focus_entity=hub_account",
		]) {
			expect(seenUrls[0]).toContain(part);
		}
	});

	test("LiveModelingProgressPanel renders 7-step indicator, E trend, Shard bar, counts, overflow warning, and (runId, status) toggle", () => {
		const ev = mkEv({
			seq: 1,
			payload: mkModelingPayload({
				phase: "synthesis",
				stage_id: "S6-02",
				stage: "Synthesizing shards (Attempt 2)",
				attempt: 2,
				max_attempts: 4,
				item_kind: "shard",
				item_label: "Shard 2",
				completed: 2,
				total: 5,
				energy_e: 6,
				v1_v6_fail_count: 1,
				v6b_fail_count: 2,
				v7_score: 92,
				hub_count: 3,
				link_count: 2,
				sat_count: 5,
				turns_used: 4,
				tokens_used: 15_200,
				decision_overflow_dropped: 2,
				recent_items: ["Merged Shard 1", "Merged Shard 2"],
			}) as unknown as Record<string, unknown>,
		});
		const state = foldModelingBatch(null, "run6-1", [
			mkEv({
				seq: 0,
				payload: mkModelingPayload({
					energy_e: 24,
					attempt: 1,
				}) as unknown as Record<string, unknown>,
			}),
			ev,
		]);

		useProjectStore.setState({
			activeProject: mkProject(),
			activeStep6Run: mkRun({
				run_id: "run6-1",
				status: "RUNNING",
				phase: "synthesis",
				attempt: 2,
			}),
			modelingProgress: state,
			sseEvents: [ev],
		});

		const m = mount(createElement(LiveModelingProgressPanel));
		try {
			const txt = m.container.textContent ?? "";
			for (const snippet of [
				"Attempt 2/4",
				"E: 24 → 6",
				"1 structural issue",
				"2 advisory notes",
				"V7 Score: 92/100",
				"3 Hubs",
				"2 Links",
				"5 Satellites",
				"Shard 2/5",
				"Decision context cap reached",
				"Survey",
				"Certify",
			]) {
				expect(txt).toContain(snippet);
			}
			expect(m.container.querySelector("progress")).toBeTruthy();

			const toggleBtn = findBtn(m.container, "Modeling Progress");
			expect(toggleBtn?.getAttribute("aria-expanded")).toBe("true");
			flushSync(() => toggleBtn?.click());
			expect(toggleBtn?.getAttribute("aria-expanded")).toBe("false");

			// Re-expand on RUNNING, then transition to COMPLETED -> resets manualToggle and auto-collapses
			flushSync(() => toggleBtn?.click());
			expect(toggleBtn?.getAttribute("aria-expanded")).toBe("true");
			flushSync(() => {
				useProjectStore.setState({
					activeStep6Run: mkRun({
						run_id: "run6-1",
						status: "COMPLETED",
						phase: "certify",
					}),
				});
			});
			expect(toggleBtn?.getAttribute("aria-expanded")).toBe("false");
		} finally {
			m.unmount();
		}
	});

	test("VaultRunPreviewView handles 404 gracefully, debounces refreshPreview at 1200ms, stays read-only, and passes canvas props", async () => {
		let previewCalls = 0;
		let returnNotFound = true;
		installFetchRouter([
			{
				match: (u) => u.includes("/runs/run6-1/preview"),
				handle: () => {
					previewCalls += 1;
					return returnNotFound
						? jsonRes(
								{
									error_code: "RESOURCE_NOT_FOUND",
									detail: "Draft preview not ready yet.",
								},
								404,
							)
						: jsonRes(mkPreview());
				},
			},
		]);

		useProjectStore.setState({
			activeProject: mkProject(),
			modelingProgress: {
				runId: "run6-1",
				activePhase: "synthesis",
				lastStageId: "S6-02",
				lastStageLabel: "Synthesizing",
				lastStatus: null,
				attempt: 1,
				energyE: null,
				maxAttempts: 4,
				refreshPreviewTick: 0,
			},
		});

		const m = mount(
			createElement(VaultRunPreviewView, {
				projectId: "p-s3",
				runId: "run6-1",
				attempt: 1,
				maxAttempts: 4,
			}),
		);
		try {
			await flushUntil(() => previewCalls >= 1);
			await flush();
			expect(m.container.textContent).toContain(
				"Waiting for Attempt 1 draft...",
			);
			expect(m.container.querySelector('[role="alert"]')).toBeNull();

			// Two rapid ticks coalesce into 1 fetch after 1200ms debounce
			returnNotFound = false;
			const baseProgress = useProjectStore.getState().modelingProgress;
			if (!baseProgress) throw new Error("Expected modelingProgress");
			for (const tick of [1, 2]) {
				flushSync(() => {
					useProjectStore.setState({
						modelingProgress: {
							...baseProgress,
							attempt: 2,
							refreshPreviewTick: tick,
						},
					});
				});
			}
			expect(previewCalls).toBe(1);

			await new Promise((r) => setTimeout(r, 1300));
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			expect(previewCalls).toBe(2);
			const txt = m.container.textContent ?? "";
			expect(txt).toContain(
				"Live Draft Preview · Attempt 2/4 · Uncertified · Read-Only",
			);
			expect(txt).toContain("hub_account");
			expect(txt).toContain("sat_account_pii");
			expect(txt).toContain(
				"Draft 3-Hop Lineage (3 nodes) · Focus: hub_account",
			);
			expect(txt).not.toContain("Waive");
			expect(txt).not.toContain("Export");

			const canvas = m.container.querySelector(
				'section[aria-label="Read-Only Draft Vault Lineage Graph"]',
			) as unknown as HTMLElement;
			expect(canvas).toBeTruthy();
			expect(canvas.style.height).toBe("400px");
			expect(canvas.querySelector(".react-flow__minimap")).toBeNull();
		} finally {
			m.unmount();
		}
	});

	test("VaultModelPage separates pre-certification preview vs post-certification Certified Wave N | Live Draft Preview switcher", async () => {
		installFetchRouter([
			{
				match: (u) => u.includes("/runs/run6-prev/preview"),
				handle: () => jsonRes(mkPreview({ run_id: "run6-prev" })),
			},
			{
				match: (u) => u.includes("/vault/entities/"),
				handle: () => jsonRes({}, 404),
			},
			{
				match: (u) => u.includes("/vault/entities"),
				handle: () =>
					jsonRes({
						items: [
							{
								entity_name: "hub_certified_order",
								zone: "Z2",
								dv_role: "hub",
								col_count: 3,
								is_pii: false,
								is_planned_concept: false,
								plain_summary: "Certified hub",
								parent_or_hub: null,
								wave_tag: null,
							},
						],
						page: { total: 1, limit: 50, offset: 0, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
							wave_id: "wave-1",
						},
					}),
			},
		]);

		// 1. Pre-certification with live step6 run: model tab shows VaultRunPreviewView; scorecard shows empty state
		useProjectStore.setState({
			activeProject: mkProject({ active_vault_ir_rev_id: null }),
			currentUrl: "/projects/p-s3/vault?tab=model",
			activeStep6Run: mkRun({
				run_id: "run6-prev",
				status: "RUNNING",
				attempt: 2,
			}),
		});

		const m = mount(createElement(VaultModelPage));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			expect(m.container.textContent).toContain("Modeling Progress");
			expect(m.container.textContent).toContain(
				"Live Draft Preview · Attempt 2/4 · Uncertified · Read-Only",
			);

			flushSync(() => {
				useProjectStore.setState({
					currentUrl: "/projects/p-s3/vault?tab=scorecard",
				});
			});
			expect(m.container.textContent).toContain("No Vault Model Built Yet");

			// 2. Post-certification with active step6 run: model tab defaults to Certified Wave 1 and offers switcher
			flushSync(() => {
				useProjectStore.setState({
					activeProject: mkProject({
						active_vault_ir_rev_id: "ir-wave-1",
						open_wave_id: "wave-1",
					}),
					currentUrl: "/projects/p-s3/vault?tab=model",
				});
			});
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_certified_order"),
			);
			expect(m.container.textContent).toContain("Certified Wave 1");
			expect(m.container.textContent).toContain(
				"Live Draft Preview (Attempt 2)",
			);
			expect(m.container.textContent).not.toContain("Uncertified · Read-Only");

			const previewSwitchBtn = findBtn(
				m.container,
				"Live Draft Preview (Attempt 2)",
			);
			expect(previewSwitchBtn).toBeTruthy();
			flushSync(() => previewSwitchBtn?.click());
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			expect(m.container.textContent).toContain("Uncertified · Read-Only");
			expect(m.container.textContent).toContain("hub_account");
		} finally {
			m.unmount();
		}
	});
});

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
		returnValue: string;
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
const { createInitialOntologyState, mergeSseEvents, useProjectStore } =
	await import("../src/store/projectStore");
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
		{
			card_id: "hq-1",
			source_step: "step6_hold",
			title: "Confirm Account Key",
			plain_summary: "Pick natural business key.",
			why_it_matters: "Stabilizes Hub keys.",
			lock_in_option_label: "Keep scoped",
			flexible_option_label: "Global",
			recommended_option_id: "opt-a",
			is_non_waivable_conflict: false,
			sample_evidence: [],
			options: [
				{
					option_id: "opt-a",
					label: "Keep scoped",
					description: "Source-scoped key.",
					implications: "Safe.",
				},
			],
		},
		{
			card_id: "hz-1",
			source_step: "step6_horizon",
			title: "Horizon Scope",
			plain_summary: "Confirm horizon boundary.",
			why_it_matters: "Prevents rework.",
			lock_in_option_label: "Scoped",
			flexible_option_label: "Flexible",
			recommended_option_id: "opt-hz",
			is_non_waivable_conflict: false,
			sample_evidence: [],
			options: [
				{
					option_id: "opt-hz",
					label: "Scoped",
					description: "Scoped option.",
					implications: "Balanced.",
				},
			],
		},
		{
			card_id: "v6b-1",
			source_step: "step6_v6b",
			title: "Split High-Volatility Satellite",
			plain_summary: "Consider splitting volatile attributes.",
			why_it_matters: "Reduces write amplification.",
			lock_in_option_label: "Sign waiver",
			flexible_option_label: "Refactor",
			recommended_option_id: "refactor",
			is_non_waivable_conflict: false,
			sample_evidence: [],
			options: [],
		},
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

		const a1 = analyzeStep6Batch(null, "run6-1", "S6-02", sameStageBatch);
		expect(a1).toEqual({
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

		const phaseTransition = analyzeStep6Batch(folded, "run6-1", "S6-02", [
			mkEv({
				seq: 4,
				payload: {
					stage_id: "S6-03",
					stage: "Running gates",
					status: "RUNNING",
				},
			}),
		]);
		expect(phaseTransition.needsRunRefresh).toBe(true);
		expect(phaseTransition.needsGuidedView).toBe(false);

		const uncertified = analyzeStep6Batch(folded, "run6-1", "S6-02", [
			mkEv({
				seq: 5,
				payload: { stage_id: "S6-02", status: "UNCERTIFIED_DRAFT" },
			}),
		]);
		expect(uncertified).toEqual({
			needsRunRefresh: true,
			needsGuidedView: true,
			holdCp: false,
		});

		const holdEv = analyzeStep6Batch(folded, "run6-1", "S6-02", [
			mkEv({ seq: 6, event_type: "HOLD_CHECKPOINTED", payload: {} }),
		]);
		expect(holdEv).toEqual({
			needsRunRefresh: true,
			needsGuidedView: true,
			holdCp: true,
		});

		const termEv = analyzeStep6Batch(folded, "run6-1", "S6-02", [
			mkEv({ seq: 7, event_type: "RUN_COMPLETED", payload: {} }),
		]);
		expect(termEv.needsRunRefresh).toBe(true);
	});

	test("mergeSseEvents deduplicates by run_id:seq and startRunSse clears sseEvents on runId change", async () => {
		const m1 = mergeSseEvents(
			[mkEv({ run_id: "run-a", seq: 1 })],
			[mkEv({ run_id: "run-a", seq: 1 }), mkEv({ run_id: "run-b", seq: 1 })],
		);
		expect(m1.events.map((e) => `${e.run_id}:${e.seq}`)).toEqual([
			"run-a:1",
			"run-b:1",
		]);

		let getRunCalls = 0;
		let guidedCalls = 0;
		const sseBody = [
			`id: 1\nevent: STAGE_UPDATE\ndata: ${JSON.stringify(
				mkEv({
					run_id: "run-b",
					seq: 1,
					payload: { stage_id: "S6-02", attempt: 1, status: "RUNNING" },
				}),
			)}\n\n`,
			`id: 2\nevent: STAGE_UPDATE\ndata: ${JSON.stringify(
				mkEv({
					run_id: "run-b",
					seq: 2,
					payload: { stage_id: "S6-02", attempt: 2, status: "RUNNING" },
				}),
			)}\n\n`,
			`id: 3\nevent: STAGE_UPDATE\ndata: ${JSON.stringify(
				mkEv({
					run_id: "run-b",
					seq: 3,
					payload: { stage_id: "S6-02", status: "UNCERTIFIED_DRAFT" },
				}),
			)}\n\n`,
		].join("");

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/runs/run-b/events")) {
				const stream = new ReadableStream<Uint8Array>({
					start(ctrl) {
						ctrl.enqueue(new TextEncoder().encode(sseBody));
						init?.signal?.addEventListener("abort", () => {
							try {
								ctrl.close();
							} catch {
								/* closed */
							}
						});
					},
				});
				return new Response(stream, {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			}
			if (url.endsWith("/runs/run-b")) {
				getRunCalls += 1;
				return new Response(
					JSON.stringify(
						mkRun({
							run_id: "run-b",
							phase: "S6-02",
							status: "UNCERTIFIED_DRAFT",
						}),
					),
				);
			}
			if (url.endsWith("/runs/run-b/guided-view")) {
				guidedCalls += 1;
				return new Response(JSON.stringify(mkGuidedView()));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			activeStep6Run: mkRun({ run_id: "run-b", phase: "S6-02" }),
			sseActiveRunId: null,
			sseEvents: [mkEv({ run_id: "run-a", seq: 1 })],
		});

		void useProjectStore.getState().startRunSse("p-s3", "run-b", "step6", {
			backfillLogs: false,
			initialLastSeq: 0,
		});
		await flushUntil(() => useProjectStore.getState().guidedView !== null);

		const st = useProjectStore.getState();
		expect(st.sseEvents.every((e) => e.run_id === "run-b")).toBe(true);
		expect(st.sseEvents.length).toBe(3);
		expect(getRunCalls).toBe(1);
		expect(guidedCalls).toBe(1);
	});

	test("hydrateProjectShell enforces dual-run SSE precedence (step6 > step4) and fetches guidedView for paused step6", async () => {
		const urls: string[] = [];
		const makeSseStream = () =>
			new ReadableStream<Uint8Array>({
				start() {
					/* keep open until abort */
				},
			});

		let runsPayload: RunStateResp[] = [
			mkRun({ run_id: "r4-live", step: "step4", status: "RUNNING" }),
			mkRun({ run_id: "r6-live", step: "step6", status: "RUNNING" }),
		];

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			urls.push(url);
			if (url.endsWith("/projects/p-s3"))
				return new Response(JSON.stringify(mkProject()));
			if (url.endsWith("/sources") || url.endsWith("/evidence/documents/map"))
				return new Response("[]");
			if (url.endsWith("/runs"))
				return new Response(JSON.stringify(runsPayload));
			if (url.endsWith("/vault/status") || url.endsWith("/ontology/glossary"))
				return new Response("{}", { status: 404 });
			if (url.includes("/guided-view"))
				return new Response(JSON.stringify(mkGuidedView()));
			if (url.includes("/logs"))
				return new Response(
					JSON.stringify({ events: [], next_since_seq: null }),
				);
			if (url.includes("/events"))
				return new Response(makeSseStream(), {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			return new Response("{}");
		}) as unknown as typeof fetch;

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
		useProjectStore.setState({
			activeProject: mkProject(),
			milestoneEvents: [
				mkEv({
					run_id: "r-stage",
					seq: 1,
					payload: {
						stage: "Synthesizing candidate (Attempt 1)",
						stage_id: "S6-02",
					},
				}),
				mkEv({
					run_id: "r-hist",
					seq: 2,
					payload: { stage_id: "S6-04" },
				}),
				mkEv({
					run_id: "r-sum",
					seq: 3,
					payload: { summary: "Legacy summary" },
				}),
			],
		});

		const m1 = mount(
			createElement(MilestoneNarratorBar, {
				projectId: "p-s3",
				step: "step6",
				run: mkRun({ run_id: "r-stage" }),
			}),
		);
		expect(m1.container.textContent).toContain(
			"[STAGE_UPDATE #1] Synthesizing candidate (Attempt 1)",
		);
		m1.unmount();

		const m2 = mount(
			createElement(MilestoneNarratorBar, {
				projectId: "p-s3",
				step: "step6",
				run: mkRun({ run_id: "r-hist" }),
			}),
		);
		expect(m2.container.textContent).toContain("[STAGE_UPDATE #2] S6-04");
		m2.unmount();

		const m3 = mount(
			createElement(MilestoneNarratorBar, {
				projectId: "p-s3",
				step: "step6",
				run: mkRun({ run_id: "r-sum" }),
			}),
		);
		expect(m3.container.textContent).toContain(
			"[STAGE_UPDATE #3] Legacy summary",
		);
		m3.unmount();
	});

	test("VaultModelPage reconnects SSE on live decision/horizon resume and queues hint without auto-resuming", async () => {
		const seenUrls: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			seenUrls.push(url);
			if (url.endsWith("/decisions") || url.endsWith("/horizon")) {
				return new Response(
					JSON.stringify(mkRun({ run_id: "r6-hold", status: "RUNNING" })),
					{ status: 202 },
				);
			}
			if (url.endsWith("/controls")) {
				return new Response(
					JSON.stringify(
						mkRun({ run_id: "r6-hold", status: "HOLD_CHECKPOINTED" }),
					),
				);
			}
			if (url.endsWith("/guided-view")) {
				return new Response(JSON.stringify(mkGuidedView()));
			}
			if (url.includes("/logs")) {
				return new Response(
					JSON.stringify({ events: [], next_since_seq: null }),
				);
			}
			if (url.includes("/events")) {
				return new Response(
					new ReadableStream<Uint8Array>({
						start() {
							/* stay open until aborted */
						},
					}),
					{ status: 200, headers: { "Content-Type": "text/event-stream" } },
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-s3/vault?tab=model",
			activeStep6Run: mkRun({
				run_id: "r6-hold",
				status: "HOLD_CHECKPOINTED",
			}),
			guidedView: mkGuidedView(),
		});

		const m = mount(createElement(VaultModelPage));
		try {
			// Ask AI to Refactor queues hint without auto-resuming and shows confirmation banner + announcement
			const refactorBtn = findBtn(m.container, "Ask AI to Refactor Instead");
			expect(refactorBtn).toBeTruthy();
			flushSync(() => refactorBtn?.click());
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
			const submitHoldBtn = findBtn(m.container, "Submit Choice & Resume");
			expect(submitHoldBtn).toBeTruthy();
			flushSync(() => submitHoldBtn?.click());
			await flushUntil(() =>
				seenUrls.some((u) => u.includes("/runs/r6-hold/events")),
			);
			expect(
				seenUrls.some((u) => u.includes("/runs/r6-hold/logs?since_seq=0")),
			).toBe(true);

			// Reset to HOLD_CHECKPOINTED and verify Horizon submit also restarts SSE when RUNNING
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
			const horizonBtn = findBtn(
				m.container,
				"Confirm Business Choice & Certify Wave 1",
			);
			expect(horizonBtn).toBeTruthy();
			flushSync(() => horizonBtn?.click());
			await flushUntil(() =>
				seenUrls.some((u) => u.includes("/runs/r6-hold/events")),
			);
			expect(seenUrls.some((u) => u.endsWith("/horizon"))).toBe(true);
		} finally {
			m.unmount();
		}
	});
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
	refresh_preview: true,
	...over,
});

const mkPreviewResp = (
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
				mkEv({
					payload: s3ShardPayload as unknown as Record<string, unknown>,
				}),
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
		expect(folded).not.toBeNull();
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
		let capturedUrl = "";
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			capturedUrl = String(input);
			return new Response(JSON.stringify(mkPreviewResp()));
		}) as unknown as typeof fetch;

		const res = await api.getVaultRunPreview("p-s3", "run6-1", {
			zone: "Z2",
			q: "acct",
			limit: 25,
			offset: 50,
			focusEntity: "hub_account",
		});
		expect(res.is_preview).toBe(true);
		expect(capturedUrl).toContain("/api/v1/projects/p-s3/runs/run6-1/preview");
		expect(capturedUrl).toContain("zone=Z2");
		expect(capturedUrl).toContain("q=acct");
		expect(capturedUrl).toContain("limit=25");
		expect(capturedUrl).toContain("offset=50");
		expect(capturedUrl).toContain("focus_entity=hub_account");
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
			expect(txt).toContain("Attempt 2/4");
			expect(txt).toContain("E: 24 → 6");
			expect(txt).toContain("1 structural issue");
			expect(txt).toContain("2 advisory notes");
			expect(txt).toContain("V7 Score: 92/100");
			expect(txt).toContain("3 Hubs");
			expect(txt).toContain("2 Links");
			expect(txt).toContain("5 Satellites");
			expect(txt).toContain("Shard 2/5");
			expect(txt).toContain("Decision context cap reached");
			expect(txt).toContain("Survey");
			expect(txt).toContain("Certify");
			expect(m.container.querySelector("progress")).toBeTruthy();

			// Collapse manually on RUNNING, then status changes to HOLD_CHECKPOINTED -> stays collapsed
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

	test("VaultRunPreviewView handles 404 gracefully, debounces refreshPreview at 1200ms, and stays read-only", async () => {
		let previewCalls = 0;
		let returnNotFound = true;
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/runs/run6-1/preview")) {
				previewCalls += 1;
				if (returnNotFound) {
					return new Response(
						JSON.stringify({
							error_code: "RESOURCE_NOT_FOUND",
							detail: "Draft preview not ready yet.",
						}),
						{ status: 404 },
					);
				}
				return new Response(JSON.stringify(mkPreviewResp()));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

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

			// Trigger two rapid refreshPreview ticks -> debounced 1200ms into 1 fetch
			returnNotFound = false;
			const baseProgress = useProjectStore.getState().modelingProgress;
			if (!baseProgress) throw new Error("Expected modelingProgress");
			flushSync(() => {
				useProjectStore.setState({
					modelingProgress: {
						...baseProgress,
						attempt: 2,
						refreshPreviewTick: 1,
					},
				});
			});
			flushSync(() => {
				useProjectStore.setState({
					modelingProgress: {
						...baseProgress,
						attempt: 2,
						refreshPreviewTick: 2,
					},
				});
			});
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
			expect(txt).not.toContain("Waive");
			expect(txt).not.toContain("Export");
		} finally {
			m.unmount();
		}
	});

	test("VaultModelPage separates pre-certification preview vs post-certification Certified Wave N | Live Draft Preview switcher", async () => {
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/runs/run6-prev/preview")) {
				return new Response(
					JSON.stringify(mkPreviewResp({ run_id: "run6-prev" })),
				);
			}
			if (url.includes("/vault/entities/")) {
				return new Response("{}", { status: 404 });
			}
			if (url.includes("/vault/entities")) {
				return new Response(
					JSON.stringify({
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
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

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

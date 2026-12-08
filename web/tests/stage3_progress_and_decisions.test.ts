import { afterEach, describe, expect, test } from "bun:test";
import { Window } from "happy-dom";

const win = new Window({ url: "http://127.0.0.1:8420/" });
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
const { analyzeStep6Batch, foldModelingBatch } = await import(
	"../src/store/modelingProgressSelectors"
);
const { createInitialOntologyState, mergeSseEvents, useProjectStore } =
	await import("../src/store/projectStore");
const { MilestoneNarratorBar } = await import(
	"../src/components/MilestoneNarratorBar"
);
const { VaultModelPage } = await import("../src/pages/VaultModelPage");

import type {
	GuidedRunView,
	ProjectState,
	RunStateResp,
	RunStreamEvent,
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

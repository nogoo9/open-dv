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
const { GuidedDecisionCard } = await import(
	"../src/components/GuidedDecisionCard"
);
const { ModelingStrategyDialog } = await import(
	"../src/components/ModelingStrategyDialog"
);
const { VaultDecisionsTab } = await import(
	"../src/components/VaultDecisionsTab"
);
const { VaultHoldCardsSection } = await import(
	"../src/components/VaultHoldCardsSection"
);
const { VaultScorecardTab } = await import(
	"../src/components/VaultScorecardTab"
);
const { VaultModelPage } = await import("../src/pages/VaultModelPage");
const { isExemptIntraRouteChange, useProjectStore } = await import(
	"../src/store/projectStore"
);

import type {
	GuidedDecisionCard as GuidedDecisionCardDTO,
	GuidedRunView,
	ProjectModelingDecision,
	ProjectState,
	RunStateResp,
	ScorecardCheckRow,
	WaiverSubmitReq,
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
	status: "HOLD_CHECKPOINTED",
	phase: "S6-05",
	attempt: 2,
	last_seq: 6,
	budget_turns_used: 3,
	budget_tokens_used: 9000,
	elapsed_seconds: 15,
	effective_max_turns: 30,
	effective_max_tokens: 400_000,
	effective_timeout_seconds: 900,
	policy: "balanced",
	pending_questions: [],
	...over,
});

const mkCard = (
	over: Partial<GuidedDecisionCardDTO> = {},
): GuidedDecisionCardDTO => ({
	card_id: "hq-1",
	source_step: "step6_hold",
	title: "Confirm Account Key",
	plain_summary: "Pick natural business key.",
	why_it_matters: "Stabilizes Hub keys.",
	lock_in_option_label: "Global",
	flexible_option_label: "Scoped",
	recommended_option_id: "opt-rec",
	is_non_waivable_conflict: false,
	sample_evidence: [],
	options: [
		{
			option_id: "opt-alt",
			label: "Global Key",
			description: "Unify across feeds.",
			implications: "Higher lock-in.",
		},
		{
			option_id: "opt-rec",
			label: "Source-Scoped Key",
			description: "Isolate per source.",
			implications: "Safe evolution.",
		},
	],
	...over,
});

const mkGuidedView = (over: Partial<GuidedRunView> = {}): GuidedRunView => ({
	headline: "Review Choices",
	milestone_index: 2,
	steps_summary: [],
	ontology_rev_id: "ont-1.0.0",
	policy: "balanced",
	step4_run_id: null,
	entities: [],
	explainers: {},
	decision_cards: [],
	v6b_waiver_targets: {},
	readiness_brief: {
		wave_number: 1,
		certification_label: "UNCERTIFIED",
		confidence_summary: "Waiting for steward choice.",
		plain_highlights: [],
		watchlist: [],
		blocked_reasons: [],
	},
	technical_drawer: { v7_score: 90, diagnostic_codes: [] },
	...over,
});

const mkDecision = (
	over: Partial<ProjectModelingDecision> = {},
): ProjectModelingDecision => ({
	decision_id: "dec-1",
	dedup_key: "key_scope:hub_account",
	created_wave_id: "wave-1",
	origin: "manual_steward",
	status: "ACTIVE",
	title: "Isolate custodian account keys",
	custom_direction: "Scope hub_account BK by source system.",
	rationale: "Avoids cross-custodian collisions.",
	risk_category: "key_scope",
	scope_entities: ["hub_account"],
	scope_tables: ["src_accounts"],
	scope_concepts: ["CustodyAccount"],
	linked_waiver_ids: [],
	created_at: "2026-12-01T00:00:00Z",
	updated_at: "2026-12-01T00:00:00Z",
	...over,
});

const jsonRes = (data: unknown, status = 200) =>
	new Response(JSON.stringify(data), { status });

type FetchRoute = {
	match: (url: string, method: string) => boolean;
	handle: (url: string, init?: RequestInit) => Response | Promise<Response>;
};

const installFetchRouter = (routes: FetchRoute[]) => {
	globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input);
		const method = init?.method ?? "GET";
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

const setNativeValue = (
	el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
	val: string,
) => {
	const proto =
		el.tagName === "TEXTAREA"
			? win.HTMLTextAreaElement.prototype
			: el.tagName === "SELECT"
				? win.HTMLSelectElement.prototype
				: win.HTMLInputElement.prototype;
	const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
	if (setter) setter.call(el, val);
	else el.value = val;
	el.dispatchEvent(
		new win.Event("input", { bubbles: true }) as unknown as Event,
	);
	el.dispatchEvent(
		new win.Event("change", { bubbles: true }) as unknown as Event,
	);
};

const submitForm = (form: HTMLFormElement) => {
	flushSync(() => {
		form.dispatchEvent(
			new win.Event("submit", {
				bubbles: true,
				cancelable: true,
			}) as unknown as Event,
		);
	});
};

const noopCallbacks = {
	onSubmitDecision: async () => undefined,
	onSubmitHorizon: async () => undefined,
	onSubmitWaiver: async () => undefined,
	onAskAiRefactor: async () => undefined,
	onNavigateStep4: () => undefined,
	onNavigateDecision: () => undefined,
};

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

describe("Phase 3 Stage 3 Decisions, Conflict Triage & Strategy UI", () => {
	test("EXEMPT_QUERY_KEYS includes decision so intra-tab decision links bypass dirty guard", () => {
		expect(
			isExemptIntraRouteChange(
				"/projects/p-s3/vault?tab=decisions",
				"/projects/p-s3/vault?tab=decisions&decision=dec-1",
			),
		).toBe(true);
		expect(
			isExemptIntraRouteChange(
				"/projects/p-s3/vault?tab=decisions&decision=dec-1",
				"/projects/p-s3/vault?tab=decisions&decision=dec-2",
			),
		).toBe(true);
		expect(
			isExemptIntraRouteChange(
				"/projects/p-s3/vault?tab=decisions",
				"/projects/p-s3/vault?tab=decisions&unexpected=1",
			),
		).toBe(false);

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-s3/vault?tab=scorecard",
		});
		useProjectStore.getState().setDirtyFlag("step6Decisions", true);
		expect(
			useProjectStore
				.getState()
				.navigate("/projects/p-s3/vault?tab=decisions&decision=dec-1"),
		).toBe(true);
		expect(useProjectStore.getState().pendingNav).toBeNull();
		expect(useProjectStore.getState().navigate("/projects/p-s3/setup")).toBe(
			false,
		);
		expect(useProjectStore.getState().pendingNav).not.toBeNull();
	});

	test("VaultHoldCardsSection scopes pendingHoldAnswers to step6_hold, seeds defaults, and submits one batch", async () => {
		const submittedBatches: Record<string, string>[] = [];
		const c1 = mkCard({ card_id: "hq-1", recommended_option_id: "opt-rec" });
		const c2 = mkCard({
			card_id: "hq-2",
			title: "Confirm Link Driving Key",
			recommended_option_id: "",
			options: [
				{
					option_id: "opt-first",
					label: "First Option",
					description: "Default fallback.",
					implications: "Minimal risk.",
				},
				{
					option_id: "opt-second",
					label: "Second Option",
					description: "Alternate key.",
					implications: "Medium risk.",
				},
			],
		});
		const cNonWaivable = mkCard({
			card_id: "hq-nw",
			source_step: "step6_hold",
			title: "Non-waivable conflict hold",
			is_non_waivable_conflict: true,
			conflicting_decision_ids: ["dec-conflict"],
		});
		const cHorizon = mkCard({
			card_id: "hz-1",
			source_step: "step6_horizon",
			title: "Horizon Question",
			recommended_option_id: "opt-hz",
			options: [
				{
					option_id: "opt-hz",
					label: "Scoped Horizon",
					description: "Keep scoped.",
					implications: "Low risk.",
				},
			],
		});
		const guidedView = mkGuidedView({
			decision_cards: [c1, c2, cNonWaivable, cHorizon],
		});

		const m = mount(
			createElement(VaultHoldCardsSection, {
				...noopCallbacks,
				projectId: "p-s3",
				run: mkRun(),
				guidedView,
				onSubmitDecision: async (answers) => {
					submittedBatches.push(answers);
				},
			}),
		);
		try {
			const batchBtn = findBtn(m.container, "Submit All Choices & Resume");
			expect(batchBtn).toBeTruthy();
			expect(batchBtn?.disabled).toBe(false);
			expect(findBtn(m.container, "Submit Choice & Resume")).toBeUndefined();

			const radio2 = m.container.querySelector(
				'input[name="card-hq-2"][value="opt-second"]',
			) as unknown as HTMLInputElement;
			expect(radio2).toBeTruthy();
			flushSync(() => radio2.click());

			const customInputs = m.container.querySelectorAll(
				'input[placeholder="Or write a custom answer..."]',
			);
			expect(customInputs.length).toBe(2);
			flushSync(() => {
				setNativeValue(
					customInputs[0] as unknown as HTMLInputElement,
					"Custom Scoped BK",
				);
			});
			expect(useProjectStore.getState().dirtyFlags.step6Decisions).toBe(true);

			flushSync(() => batchBtn?.click());
			await flushUntil(() => submittedBatches.length === 1);
			expect(submittedBatches).toEqual([
				{ "hq-1": "Custom Scoped BK", "hq-2": "opt-second" },
			]);
			expect(useProjectStore.getState().dirtyFlags.step6Decisions).toBe(false);
		} finally {
			m.unmount();
		}

		const singleMount = mount(
			createElement(VaultHoldCardsSection, {
				...noopCallbacks,
				projectId: "p-s3",
				run: mkRun({ status: "HOLD_REQUESTED" }),
				guidedView: { ...guidedView, decision_cards: [c1] },
			}),
		);
		try {
			expect(
				findBtn(singleMount.container, "Submit All Choices & Resume"),
			).toBeUndefined();
			expect(
				findBtn(singleMount.container, "Submit Choice & Resume")?.disabled,
			).toBe(true);
		} finally {
			singleMount.unmount();
		}
	});

	test("GuidedDecisionCard renders source_agent, Technical Details, conflict links, suppresses non-waivable waive/refactor, and forwards linked_decision_ids", async () => {
		const navIds: string[] = [];
		const waivers: WaiverSubmitReq[] = [];

		// 1. Non-waivable V1-V6 conflict on step6_v6b suppresses Ask AI & Waiver
		const m1 = mount(
			createElement(GuidedDecisionCard, {
				...noopCallbacks,
				card: mkCard({
					card_id: "v2-card",
					source_step: "step6_v6b",
					source_agent: "verifier",
					title: "Structural BK Violation",
					is_non_waivable_conflict: true,
					conflicting_decision_ids: ["dec-v2-1"],
					technical_details: {
						rule_id: "DV-COL-007",
						affected_columns: ["acct_no", "bk_hash"],
					},
				}),
				run: mkRun(),
				projectId: "p-s3",
				waveNumber: 1,
				v6bTarget: {
					waiver_id: "w-1",
					rule_id: "DV-COL-007",
					entity_name: "hub_acct",
				},
				onNavigateDecision: (did) => navIds.push(did),
			}),
		);
		try {
			const txt = m1.container.textContent ?? "";
			expect(txt).toContain("verifier");
			expect(txt).toContain("Non-waivable structural rule conflict");
			expect(txt).toContain("Conflict: dec-v2-1");
			expect(
				findBtn(m1.container, "Ask AI to Refactor Instead"),
			).toBeUndefined();
			expect(
				findBtn(m1.container, "Review & Sign Business Waiver"),
			).toBeUndefined();

			const details = m1.container.querySelector("details");
			expect(details?.textContent).toContain("Technical Details");
			expect(details?.textContent).toContain("DV-COL-007");
			expect(details?.textContent).toContain("acct_no, bk_hash");

			const links = Array.from(m1.container.querySelectorAll("a"));
			expect(links.map((a) => a.textContent)).toEqual([
				"Revise Decision",
				"Revoke Decision",
			]);
			expect(links[0]?.getAttribute("href")).toBe(
				"/projects/p-s3/vault?tab=decisions&decision=dec-v2-1",
			);
			flushSync(() => links[0]?.click());
			expect(navIds).toEqual(["dec-v2-1"]);
		} finally {
			m1.unmount();
		}

		// 2. Waivable V6b conflict forwards linked_decision_ids on waiver submit
		const m2 = mount(
			createElement(GuidedDecisionCard, {
				...noopCallbacks,
				card: mkCard({
					card_id: "v6b-card",
					source_step: "step6_v6b",
					source_agent: "v6b",
					title: "Split Volatile Satellite",
					is_non_waivable_conflict: false,
					conflicting_decision_ids: ["dec-v6b-1"],
				}),
				run: mkRun(),
				projectId: "p-s3",
				waveNumber: 1,
				v6bTarget: {
					waiver_id: "WAIV-V6B",
					rule_id: "DV-AP-005",
					entity_name: "sat_acct",
				},
				onNavigateDecision: (did) => navIds.push(did),
				onSubmitWaiver: async (req) => {
					waivers.push(req);
				},
			}),
		);
		try {
			expect(findBtn(m2.container, "Ask AI to Refactor Instead")).toBeTruthy();
			flushSync(() =>
				findBtn(m2.container, "Review & Sign Business Waiver")?.click(),
			);

			const submitWaiverBtn = findBtn(m2.container, "Submit Signed Waiver");
			const textarea = m2.container.querySelector(
				"dialog textarea",
			) as unknown as HTMLTextAreaElement;
			expect(submitWaiverBtn?.disabled).toBe(true);
			flushSync(() => setNativeValue(textarea, "Too short (19 char)"));
			expect(submitWaiverBtn?.disabled).toBe(true);

			flushSync(() =>
				setNativeValue(
					textarea,
					"Intentional co-located satellite per business SLA.",
				),
			);
			expect(submitWaiverBtn?.disabled).toBe(false);
			submitForm(
				m2.container.querySelector("dialog form") as unknown as HTMLFormElement,
			);
			await flushUntil(() => waivers.length === 1);
			expect(waivers).toEqual([
				{
					waiver_id: "WAIV-V6B",
					rule_id: "DV-AP-005",
					entity_name: "sat_acct",
					rationale: "Intentional co-located satellite per business SLA.",
					linked_decision_ids: ["dec-v6b-1"],
				},
			]);
		} finally {
			m2.unmount();
		}
	});

	test("VaultDecisionsTab is accessible pre-certification on VaultModelPage, hydrates Decisions (N), filters, shows token meter/overflow, and creates/revises/revokes", async () => {
		const queries: string[] = [];
		const posts: Record<string, unknown>[] = [];
		const patches: { url: string; body: Record<string, unknown> }[] = [];
		let decisions: ProjectModelingDecision[] = [
			mkDecision({ decision_id: "dec-1", status: "ACTIVE" }),
			mkDecision({
				decision_id: "dec-2",
				status: "ACTIVE",
				title: "Use composite BK",
				scope_entities: [],
				scope_tables: [],
				scope_concepts: [],
			}),
		];

		installFetchRouter([
			{
				match: (u, m) => u.includes("/decisions") && m === "GET",
				handle: (u) => {
					queries.push(u);
					const st = new URL(u, "http://127.0.0.1:8420").searchParams.get(
						"status",
					);
					const filtered = st
						? decisions.filter((d) => d.status === st)
						: decisions;
					return jsonRes({
						items: filtered,
						total: filtered.length,
						active_prompt_tokens: 1250,
						token_budget_cap: 1500,
						overflow_dropped_count: 2,
					});
				},
			},
			{
				match: (u, m) => u.endsWith("/decisions") && m === "POST",
				handle: (_u, init) => {
					const body = JSON.parse(String(init?.body ?? "{}")) as Record<
						string,
						unknown
					>;
					posts.push(body);
					const created = mkDecision({
						decision_id: "dec-3",
						title: String(body.title),
						custom_direction: String(body.custom_direction),
					});
					decisions = [created, ...decisions];
					return jsonRes(created, 201);
				},
			},
			{
				match: (u, m) => u.includes("/decisions/") && m === "PATCH",
				handle: (u, init) => {
					const body = JSON.parse(String(init?.body ?? "{}")) as Record<
						string,
						unknown
					>;
					patches.push({ url: u, body });
					if (body.action === "revoke") {
						decisions = decisions.map((d) =>
							u.endsWith(`/${d.decision_id}`) ? { ...d, status: "REVOKED" } : d,
						);
					}
					if (body.action === "revise") {
						decisions = [
							mkDecision({
								decision_id: "dec-1-r2",
								custom_direction: String(body.custom_direction),
							}),
							...decisions.map((d) =>
								d.decision_id === "dec-1"
									? { ...d, status: "SUPERSEDED" as const }
									: d,
							),
						];
					}
					return jsonRes(decisions[0]);
				},
			},
		]);

		// Pre-certification VaultModelPage (?tab=decisions&decision=dec-1)
		useProjectStore.setState({
			activeProject: mkProject({ active_vault_ir_rev_id: null }),
			currentUrl: "/projects/p-s3/vault?tab=decisions&decision=dec-1",
		});
		const pageMount = mount(createElement(VaultModelPage));
		try {
			await flushUntil(() =>
				(pageMount.container.textContent ?? "").includes("Decisions (2)"),
			);
			const txt = pageMount.container.textContent ?? "";
			expect(txt).toContain("Decisions (2)");
			expect(txt).not.toContain("No Vault Model Built Yet");
			expect(txt).toContain("1,250 / 1,500 tokens");
			expect(txt).toContain("Prompt Budget Overflow:");
			expect(txt).toContain("2 oldest active decision(s) exceed");
			const focusedCard = pageMount.container.querySelector(
				'[data-decision-id="dec-1"]',
			);
			expect(focusedCard?.className).toContain("card-selected");
			expect(focusedCard?.textContent).toContain("Focused");
		} finally {
			pageMount.unmount();
		}

		// VaultDecisionsTab filter, create, revise, revoke flows
		const tabMount = mount(
			createElement(VaultDecisionsTab, { projectId: "p-s3" }),
		);
		try {
			await flushUntil(() =>
				(tabMount.container.textContent ?? "").includes("dec-1"),
			);

			flushSync(() => findBtn(tabMount.container, "REVOKED")?.click());
			await flushUntil(() => queries.some((u) => u.includes("status=REVOKED")));
			flushSync(() => findBtn(tabMount.container, "All")?.click());
			await flushUntil(() =>
				(tabMount.container.textContent ?? "").includes("dec-1"),
			);

			// Create decision
			flushSync(() =>
				findBtn(tabMount.container, "Add Steward Decision")?.click(),
			);
			const createForm = tabMount.container.querySelector(
				"form",
			) as unknown as HTMLFormElement;
			const inputs = createForm.querySelectorAll("input, textarea");
			flushSync(() => {
				setNativeValue(inputs[0] as HTMLInputElement, "Keep Trade Key");
				setNativeValue(
					inputs[1] as HTMLTextAreaElement,
					"Do not merge trade_id across venues.",
				);
				setNativeValue(inputs[2] as HTMLInputElement, "Audit lineage");
				setNativeValue(inputs[3] as HTMLInputElement, "hub_trade");
			});
			submitForm(createForm);
			await flushUntil(() =>
				(tabMount.container.textContent ?? "").includes("Keep Trade Key"),
			);
			await flush();
			expect(posts[0]).toMatchObject({
				title: "Keep Trade Key",
				custom_direction: "Do not merge trade_id across venues.",
				scope_entities: ["hub_trade"],
			});

			// Revise dec-1
			const dec1Card = tabMount.container.querySelector(
				'[data-decision-id="dec-1"]',
			) as unknown as HTMLElement;
			await flushUntil(
				() => !(findBtn(dec1Card as never, "Revise")?.disabled ?? true),
			);
			flushSync(() => findBtn(dec1Card as never, "Revise")?.click());
			const reviseForm = dec1Card.querySelector(
				"form",
			) as unknown as HTMLFormElement;
			flushSync(() => {
				setNativeValue(
					reviseForm.querySelector("textarea") as HTMLTextAreaElement,
					"Revised source-scoped BK rule.",
				);
			});
			submitForm(reviseForm);
			await flushUntil(() =>
				(tabMount.container.textContent ?? "").includes(
					"Revised source-scoped BK rule.",
				),
			);
			expect(
				patches.find((p) => p.body.action === "revise")?.body,
			).toMatchObject({
				action: "revise",
				custom_direction: "Revised source-scoped BK rule.",
			});

			// Revoke dec-2
			const dec2Card = tabMount.container.querySelector(
				'[data-decision-id="dec-2"]',
			) as unknown as HTMLElement;
			await flushUntil(
				() => !(findBtn(dec2Card as never, "Revoke")?.disabled ?? true),
			);
			flushSync(() => findBtn(dec2Card as never, "Revoke")?.click());
			await flushUntil(() => patches.some((p) => p.body.action === "revoke"));
			expect(patches.find((p) => p.body.action === "revoke")?.url).toContain(
				"/decisions/dec-2",
			);
		} finally {
			tabMount.unmount();
		}
	});

	test("VaultScorecardTab enforces 20-char waiver rationale and separates V1-V6 non-waivable vs V6b linked waiver conflicts", async () => {
		const waiversSent: Record<string, unknown>[] = [];
		const navs: string[] = [];
		const checks: ScorecardCheckRow[] = [
			{
				rule_id: "DV-COL-007",
				gate: "V2",
				severity: "BLOCKER",
				source_layer: "runtime_sqlite",
				status: "FAIL",
				title: "Ambiguous Business Key",
				plain_reason: "Decision forces colliding BK.",
				waivable: false,
				entity_refs: ["hub_account"],
				conflicting_decision_ids: ["dec-v2"],
			},
			{
				rule_id: "DV-AP-005",
				gate: "V6b",
				severity: "WARNING",
				source_layer: "runtime_sqlite",
				status: "FAIL",
				title: "Split High-Volatility Satellite",
				plain_reason: "High churn attribute group.",
				waivable: true,
				entity_refs: ["sat_account"],
				conflicting_decision_ids: ["dec-v6b"],
			},
		];

		installFetchRouter([
			{
				match: (u) => u.includes("/vault/scorecard"),
				handle: () =>
					jsonRes({
						checks,
						summary_counts: { PASS: 10, FAIL: 2 },
						page: { total: 2, limit: 50, offset: 0, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-1",
							wave_id: "wave-1",
						},
					}),
			},
			{
				match: (u, m) => u.includes("/vault/waivers") && m === "POST",
				handle: (_u, init) => {
					waiversSent.push(
						JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>,
					);
					return jsonRes({ ok: true });
				},
			},
		]);

		const m = mount(
			createElement(VaultScorecardTab, {
				projectId: "p-s3",
				onNavigateDecision: (did) => navs.push(did),
			}),
		);
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("DV-COL-007"),
			);
			const rows = Array.from(m.container.querySelectorAll("tbody tr"));
			expect(rows.length).toBe(2);

			// Row 0: V2 non-waivable -> conflict links only, 0 action buttons
			const v2Row = rows[0] as unknown as HTMLElement;
			expect(v2Row.textContent).toContain("Conflict: dec-v2");
			expect(v2Row.querySelectorAll("button").length).toBe(0);
			const v2Link = v2Row.querySelector("a");
			expect(v2Link?.getAttribute("href")).toBe(
				"/projects/p-s3/vault?tab=decisions&decision=dec-v2",
			);
			flushSync(() => v2Link?.click());
			expect(navs).toEqual(["dec-v2"]);

			// Row 1: V6b waivable -> Linked Waiver + 20-char rationale + linked_decision_ids
			const v6bRow = rows[1] as unknown as HTMLElement;
			expect(v6bRow.textContent).toContain("Conflict: dec-v6b");
			const linkedBtn = findBtn(v6bRow as never, "Linked Waiver");
			expect(linkedBtn).toBeTruthy();
			flushSync(() => linkedBtn?.click());

			const dlg = m.container.querySelector("dialog") as unknown as HTMLElement;
			expect(dlg.textContent).toContain("Linked Decisions: dec-v6b");
			const submitBtn = findBtn(dlg as never, "Sign & Submit Waiver");
			const ta = dlg.querySelector(
				"textarea",
			) as unknown as HTMLTextAreaElement;

			flushSync(() => setNativeValue(ta, "1234567890123456789"));
			expect(submitBtn?.disabled).toBe(true);

			flushSync(() =>
				setNativeValue(ta, "Approved business justification over 20 chars."),
			);
			expect(submitBtn?.disabled).toBe(false);
			submitForm(dlg.querySelector("form") as unknown as HTMLFormElement);
			await flushUntil(() => waiversSent.length === 1);
			expect(waiversSent[0]).toMatchObject({
				rule_id: "DV-AP-005",
				entity_name: "sat_account",
				rationale: "Approved business justification over 20 chars.",
				linked_decision_ids: ["dec-v6b"],
			});
		} finally {
			m.unmount();
		}
	});

	test("ModelingStrategyDialog defaults max_interrupt_rounds to 2, offers 0..4, and saves selected value", async () => {
		let patchedBody: Record<string, unknown> | null = null;
		let savedCount = 0;
		let closedCount = 0;

		installFetchRouter([
			{
				match: (u, m) => u.includes("/settings") && m === "PATCH",
				handle: (_u, init) => {
					patchedBody = JSON.parse(String(init?.body ?? "{}")) as Record<
						string,
						unknown
					>;
					return jsonRes(mkProject());
				},
			},
		]);

		const m = mount(
			createElement(ModelingStrategyDialog, {
				open: true,
				projectId: "p-s3",
				policy: "balanced",
				preferences: undefined,
				realRowProving: true,
				provingSampleRows: 200,
				onClose: () => {
					closedCount += 1;
				},
				onSaved: () => {
					savedCount += 1;
				},
			}),
		);
		try {
			const sel = m.container.querySelector(
				'select[aria-label="Max Interrupt Rounds"]',
			) as unknown as HTMLSelectElement;
			expect(sel).toBeTruthy();
			expect(sel.value).toBe("2");
			expect(Array.from(sel.options).map((o) => o.value)).toEqual([
				"0",
				"1",
				"2",
				"3",
				"4",
			]);

			flushSync(() => setNativeValue(sel, "4"));
			submitForm(
				m.container.querySelector("form") as unknown as HTMLFormElement,
			);
			await flushUntil(() => savedCount === 1 && closedCount === 1);
			expect(
				(
					patchedBody as unknown as {
						modeling_preferences: { max_interrupt_rounds: number };
					}
				).modeling_preferences.max_interrupt_rounds,
			).toBe(4);
			expect(savedCount).toBe(1);
			expect(closedCount).toBe(1);
		} finally {
			m.unmount();
		}
	});

	test("revoking a decision immediately marks VaultModelPage stale, updates wave, and offers Rebuild Vault", async () => {
		let decisions: ProjectModelingDecision[] = [
			mkDecision({ decision_id: "dec-1", status: "ACTIVE" }),
		];
		let revoked = false;
		const runPosts: string[] = [];

		installFetchRouter([
			{
				match: (u, m) => u.includes("/decisions") && m === "GET",
				handle: () =>
					jsonRes({
						items: decisions,
						total: decisions.length,
						active_prompt_tokens: revoked ? 0 : 120,
						token_budget_cap: 1500,
						overflow_dropped_count: 0,
					}),
			},
			{
				match: (u, m) => u.endsWith("/decisions/dec-1") && m === "PATCH",
				handle: (_u, init) => {
					const body = JSON.parse(String(init?.body ?? "{}")) as {
						action?: string;
					};
					if (body.action === "revoke") {
						revoked = true;
						decisions = decisions.map((d) =>
							d.decision_id === "dec-1" ? { ...d, status: "REVOKED" } : d,
						);
					}
					return jsonRes(decisions[0]);
				},
			},
			{
				match: (u, m) => u.includes("/vault/status") && m === "GET",
				handle: () =>
					jsonRes({
						project_id: "p-s3",
						freshness: {
							project_id: "p-s3",
							wave_id: revoked ? "wave-2" : "wave-1",
							wave_status: "OPEN",
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-1",
							vault_ir_sha256: "sha-1",
							sources_fingerprint: "fp-1",
							unmodeled_source_ids: [],
							is_stale: revoked,
							stale_reasons: revoked ? ["INPUT_PROVENANCE_DRIFT"] : [],
							elapsed_ms: 1,
						},
					}),
			},
			{
				match: (u, m) => u.endsWith("/projects/p-s3") && m === "GET",
				handle: () =>
					jsonRes(
						mkProject({
							active_vault_ir_rev_id: "ir-1",
							open_wave_id: revoked ? "wave-2" : "wave-1",
						}),
					),
			},
			{
				match: (u, m) => u.endsWith("/runs") && m === "POST",
				handle: (u) => {
					runPosts.push(u);
					return jsonRes(
						mkRun({ run_id: "run6-rebuild", status: "RUNNING" }),
						202,
					);
				},
			},
		]);

		useProjectStore.setState({
			activeProject: mkProject({
				active_vault_ir_rev_id: "ir-1",
				open_wave_id: "wave-1",
			}),
			vaultStatus: {
				project_id: "p-s3",
				active_wave_id: "wave-1",
				certification_status: "CERTIFIED",
				open_hold_count: 0,
				waived_rules: [],
				freshness: {
					project_id: "p-s3",
					wave_id: "wave-1",
					wave_status: "OPEN",
					ontology_rev_id: "ont-1.0.0",
					vault_ir_rev_id: "ir-1",
					vault_ir_sha256: "sha-1",
					sources_fingerprint: "fp-1",
					unmodeled_source_ids: [],
					is_stale: false,
					stale_reasons: [],
					elapsed_ms: 1,
				},
			} as never,
			latestFreshness: null,
			currentUrl: "/projects/p-s3/vault?tab=decisions",
		});

		const m = mount(createElement(VaultModelPage));
		try {
			await flushUntil(() => (m.container.textContent ?? "").includes("dec-1"));
			expect(m.container.textContent).toContain("Build Vault");
			expect(m.container.textContent).not.toContain(
				"Open wave is stale — Vault rebuild required",
			);

			const card = m.container.querySelector(
				'[data-decision-id="dec-1"]',
			) as unknown as HTMLElement;
			await flushUntil(
				() => !(findBtn(card as never, "Revoke")?.disabled ?? true),
			);
			flushSync(() => findBtn(card as never, "Revoke")?.click());

			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Open wave is stale — Vault rebuild required",
				),
			);
			expect(m.container.textContent).toContain("Wave: wave-2");
			expect(m.container.textContent).toContain("Rebuild Vault");
			expect(card.textContent).toContain("Vault rebuild required:");

			const cardRebuildBtn = findBtn(card as never, "Rebuild Vault");
			expect(cardRebuildBtn).toBeTruthy();
			flushSync(() => cardRebuildBtn?.click());
			await flushUntil(() => runPosts.length === 1);
			expect(runPosts[0]).toContain("/projects/p-s3/runs");
		} finally {
			useProjectStore.setState({ vaultStatus: null, latestFreshness: null });
			m.unmount();
		}
	});
});

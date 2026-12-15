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

const { createElement } = await import("react");
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const { FORBIDDEN_GUIDED_JARGON } = await import("../src/api/openapi");
const { gradePillClass } = await import(
	"../src/components/vaultAnalysisHelpers"
);
const { VaultConstraintsTab } = await import(
	"../src/components/VaultConstraintsTab"
);
const { VaultReadinessHeader } = await import(
	"../src/components/VaultReadinessHeader"
);
const { VaultScoreTab } = await import("../src/components/VaultScoreTab");
const { VaultModelPage } = await import("../src/pages/VaultModelPage");
const { useProjectStore } = await import("../src/store/projectStore");

import type {
	ConstraintsReport,
	ProjectState,
	VaultConstraintsResp,
	VaultScoreReport,
	VaultScoreResp,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "p-v2",
	domain_namespace: "asset_management",
	active_ontology_rev_id: "ont-1.0.0",
	open_wave_id: "wave-1",
	latest_sealed_wave_id: null,
	active_vault_ir_rev_id: "ir-wave-1",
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

const mkFreshness = () => ({
	project_id: "p-v2",
	wave_id: "wave-1",
	wave_status: "OPEN" as const,
	ontology_rev_id: "ont-1.0.0",
	vault_ir_rev_id: "ir-wave-1",
	sources_fingerprint: "fp-1",
	is_stale: false,
	stale_reasons: [],
	elapsed_ms: 12,
});

const mkScoreReport = (
	over: Partial<VaultScoreReport> = {},
): VaultScoreReport => ({
	schema_version: 1,
	ir_sha256: "sha-ir-1",
	overall_score: 72,
	raw_score_before_waivers: 64,
	grade: "PROVISIONAL_C",
	caps_applied: ["BLOCKER_CAP"],
	waived_count: 1,
	accepted_count: 2,
	legacy_brk_scope_count: 0,
	input_coverage: {
		ratio: 0.65,
		has_profiles: true,
		has_ontology: false,
		has_symbolic_verifier: true,
		has_matched_v6_prover: false,
		has_matched_v8_horizon: true,
		missing_inputs: ["ontology", "v6_prover"],
	},
	pillars: [
		{
			pillar: "structural_purity",
			weight: 0.25,
			status: "SCORED",
			applicable_entities: 2,
			score: 70,
			raw_score_before_waivers: 60,
			deduction_count: 1,
			deductions: [],
		},
		{
			pillar: "evolution",
			weight: 0.25,
			status: "SCORED",
			applicable_entities: 2,
			score: 75,
			raw_score_before_waivers: 75,
			deduction_count: 1,
			deductions: [],
		},
		{
			pillar: "auditability",
			weight: 0.15,
			status: "PARTIAL",
			applicable_entities: 2,
			score: 85,
			raw_score_before_waivers: 85,
			deduction_count: 0,
			deductions: [],
		},
		{
			pillar: "volatility_privacy",
			weight: 0.15,
			status: "SCORED",
			applicable_entities: 1,
			score: 90,
			raw_score_before_waivers: 90,
			deduction_count: 0,
			deductions: [],
		},
		{
			pillar: "temporal_query",
			weight: 0.1,
			status: "SCORED",
			applicable_entities: 1,
			score: 80,
			raw_score_before_waivers: 80,
			deduction_count: 0,
			deductions: [],
		},
		{
			pillar: "verification",
			weight: 0.1,
			status: "NOT_EVALUATED",
			applicable_entities: 0,
			score: null,
			raw_score_before_waivers: null,
			deduction_count: 0,
			deductions: [],
		},
	],
	entity_scores: [
		{
			entity_name: "hub_account",
			entity_role: "hub",
			score: 62,
			raw_score_before_waivers: 52,
			pillar_scores: { structural_purity: 62 },
			active_deduction_count: 2,
			highest_severity: "BLOCKER",
		},
		{
			entity_name: "sat_account_profile",
			entity_role: "sat",
			score: 92,
			raw_score_before_waivers: 92,
			pillar_scores: { volatility_privacy: 92 },
			active_deduction_count: 0,
			highest_severity: null,
		},
	],
	deductions: [],
	remediation_clusters: [
		{
			cluster_id: "rc-1",
			defect_family: "HUB_KEY_TIER",
			root_target: "hub_account.acct_seq",
			affected_entities: ["hub_account"],
			recoverable_points: 18,
			recommended_action: "Replace surrogate sequence key with natural BK.",
		},
	],
	v8_horizon_summary: {
		status: "AVAILABLE",
		run_id: "run6-1",
		verdict: null,
	},
	...over,
});

const mkConstraintsReport = (
	over: Partial<ConstraintsReport> = {},
): ConstraintsReport => ({
	schema_version: 1,
	ir_sha256: "sha-ir-1",
	wave_number: 1,
	input_coverage: {
		ratio: 1,
		has_profiles: true,
		has_ontology: true,
		has_symbolic_verifier: true,
		has_matched_v6_prover: true,
		has_matched_v8_horizon: true,
		missing_inputs: [],
	},
	risk_count: 1,
	commitment_count: 1,
	by_blast_radius: {
		IRREVERSIBLE_REKEY: 1,
		NEW_STRUCTURE_REQUIRED: 0,
		DOWNSTREAM_QUERY_DEBT: 0,
		ADDITIVE_MITIGABLE: 1,
	},
	findings: [],
	evo_guarantees: [
		{
			evo_id: "EVO-01",
			title: "Additive Satellite Split",
			mechanism: "Create sat_*_ext without mutating existing satellites.",
			applies_to_entities: ["sat_account_profile"],
		},
	],
	horizon_summary: {
		status: "AVAILABLE",
		run_id: "run6-1",
		verdict: {
			score: 88,
			classification: "NEEDS_STEER",
			absorbed_natively: ["BRK-01"],
			bucket_a_ops: [
				{
					operator: "SET_BKCC",
					target_hub: "hub_account",
					params: { bkcc: "CRM" },
				},
			],
			bucket_b_questions: [
				{
					question_id: "hq-1",
					brk_code: "BRK-02",
					title: "Multi-custodian account keys",
					prompt: "Confirm BKCC policy.",
					impact_summary: "Prevents key collisions across feeds.",
					options: [],
				},
			],
			bucket_c_watchlist: ["Monitor high-frequency balance updates."],
		},
	},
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

const setNativeValue = (
	el: HTMLInputElement | HTMLSelectElement,
	val: string,
) => {
	const proto =
		el.tagName === "SELECT"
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
		currentUrl: "/",
	});
});

describe("Phase 1E Stage-3 Score & Lock-In Constraints Tabs", () => {
	test("VaultModelPage redirects legacy ?tab=fragility to constraints and renders 6 tabs in exact order", async () => {
		const seenUrls: string[] = [];
		const scoreResp: VaultScoreResp = {
			report: mkScoreReport(),
			entity_items: mkScoreReport().entity_scores,
			page: { limit: 50, offset: 0, total: 2, has_more: false },
			freshness: mkFreshness(),
		};
		const constResp: VaultConstraintsResp = {
			report: mkConstraintsReport(),
			items: [
				{
					finding_id: "c-risk-1",
					rule_id: "CON-HUB-003",
					kind: "RISK",
					domain: "HUB_IDENTITY_KEYS",
					defect_family: "HUB_KEY_TIER",
					blast_radius: "IRREVERSIBLE_REKEY",
					severity: "BLOCKER",
					entity_name: "hub_account",
					entity_role: "hub",
					signal_source: "profile",
					title: "Sequential Hub business key",
					summary: "Account Hub uses an auto-incrementing sequence key.",
					breaking_business_shape: "Feed replay renumbers keys",
					impact: "Requires full downstream re-keying",
					recommended_action: "Promote natural account number to Hub BK",
					governance_status: "ACTIVE",
				},
			],
			page: { limit: 50, offset: 0, total: 1, has_more: false },
			freshness: mkFreshness(),
		};

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			seenUrls.push(url);
			if (url.includes("/vault/score")) {
				return new Response(JSON.stringify(scoreResp));
			}
			if (url.includes("/vault/constraints")) {
				return new Response(JSON.stringify(constResp));
			}
			if (url.includes("/decisions")) {
				return new Response(JSON.stringify({ items: [], total: 0 }));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-v2/vault?tab=fragility",
		});

		const m = mount(createElement(VaultModelPage));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("Sequential Hub business key"),
			);
			expect(useProjectStore.getState().currentUrl).toContain(
				"tab=constraints",
			);
			const tabs = Array.from(m.container.querySelectorAll('[role="tab"]')).map(
				(t) => t.textContent?.trim(),
			);
			expect(tabs).toEqual([
				"Model",
				"Model Score",
				"Lock-In & Constraints",
				"Rule Scorecard",
				"Sample Proofs",
				"Decisions (0)",
			]);
			expect(m.container.textContent).toContain("Score: 72 / 100");
			expect(m.container.textContent).toContain("Grade PROVISIONAL_C");
			expect(m.container.textContent).toContain("1 RISK");
			expect(seenUrls.some((u) => u.includes("/vault/constraints"))).toBe(true);
		} finally {
			m.unmount();
		}
	});

	test("VaultReadinessHeader and VaultScoreTab render score, raw comparison, 6 pillars, worst-first entities, remediation clusters & WCAG attributes", async () => {
		const scoreUrls: string[] = [];
		const baseReport = mkScoreReport();
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			scoreUrls.push(url);
			const ignore = url.includes("ignore_waivers=true");
			const report = ignore
				? mkScoreReport({
						overall_score: 64,
						waived_count: 0,
						accepted_count: 0,
					})
				: baseReport;
			return new Response(
				JSON.stringify({
					report,
					entity_items: report.entity_scores,
					page: { limit: 50, offset: 0, total: 2, has_more: false },
					freshness: mkFreshness(),
				} satisfies VaultScoreResp),
			);
		}) as unknown as typeof fetch;

		const headerMount = mount(
			createElement(VaultReadinessHeader, {
				projectId: "p-v2",
				scoreReport: baseReport,
				constraintsReport: mkConstraintsReport(),
			}),
		);
		try {
			const txt = headerMount.container.textContent ?? "";
			expect(txt).toContain("Advisory Only · Never blocks wave seal");
			expect(txt).toContain("Score: 72 / 100");
			expect(txt).toContain("Grade PROVISIONAL_C");
			expect(txt).toContain("Raw: 64");
			expect(txt).toContain("WAIVED: 1");
			expect(txt).toContain("ACCEPTED: 2");
			expect(txt).toContain("Blocker Cap (BLOCKER_CAP)");
			expect(txt).toContain("Coverage: 65%");
			expect(txt).toContain("1 RISK");
		} finally {
			headerMount.unmount();
		}

		const focused: string[] = [];
		const scoreMount = mount(
			createElement(VaultScoreTab, {
				projectId: "p-v2",
				onFocusEntity: (e) => focused.push(e),
			}),
		);
		try {
			await flushUntil(() =>
				(scoreMount.container.textContent ?? "").includes("hub_account"),
			);
			const txt = scoreMount.container.textContent ?? "";
			expect(txt).toContain("Overall: 72 / 100");
			expect(txt).toContain("Raw before waivers: 64");
			expect(txt).toContain("Missing input: ontology");
			expect(txt).toContain("Structural Purity");
			expect(txt).toContain("Verification");
			expect(txt).toContain("+18 pts recoverable");
			expect(txt).toContain("HUB_KEY_TIER");

			const thScopes = Array.from(scoreMount.container.querySelectorAll("th"))
				.map((th) => th.getAttribute("scope"))
				.every((s) => s === "col");
			expect(thScopes).toBe(true);

			const nonTypedButtons = Array.from(
				scoreMount.container.querySelectorAll("button"),
			).filter((b) => b.getAttribute("type") !== "button");
			expect(nonTypedButtons.length).toBe(0);

			const rawBtn = findBtn(scoreMount.container, "Compare Raw");
			expect(rawBtn?.getAttribute("aria-pressed")).toBe("false");
			flushSync(() => rawBtn?.click());
			await flushUntil(() =>
				scoreUrls.some((u) => u.includes("ignore_waivers=true")),
			);
			expect(
				findBtn(scoreMount.container, "Showing Raw")?.getAttribute(
					"aria-pressed",
				),
			).toBe("true");

			const entLink = scoreMount.container.querySelector(
				'a[href*="focus_entity=hub_account"]',
			) as unknown as HTMLAnchorElement | null;
			expect(entLink).toBeTruthy();
			flushSync(() => entLink?.click());
			expect(focused).toEqual(["hub_account"]);
		} finally {
			scoreMount.unmount();
		}
	});

	test("VaultConstraintsTab toggles Risks vs Pre-Seal Commitments, syncs URL query filters, renders EVO-01..08 & AI Advisory (Opt-In)", async () => {
		const requestedUrls: string[] = [];
		const riskItem = {
			finding_id: "r-1",
			rule_id: "CON-SAT-001",
			kind: "RISK" as const,
			domain: "SATELLITE_GRANULARITY_HISTORY" as const,
			defect_family: "SINGLE_ACTIVE_SAT" as const,
			blast_radius: "NEW_STRUCTURE_REQUIRED" as const,
			severity: "HIGH" as const,
			entity_name: "sat_account_profile",
			entity_role: "sat" as const,
			signal_source: "ontology" as const,
			title: "Single-active satellite fanout",
			summary: "High-churn attributes share one satellite.",
			breaking_business_shape: "Mixed rate of change",
			impact: "Write amplification",
			recommended_action: "Split volatile attributes.",
			governance_status: "ACTIVE" as const,
		};
		const commitItem = {
			...riskItem,
			finding_id: "c-1",
			rule_id: "CON-HUB-001",
			kind: "COMMITMENT" as const,
			domain: "HUB_IDENTITY_KEYS" as const,
			defect_family: "HUB_KEY_TIER" as const,
			blast_radius: "IRREVERSIBLE_REKEY" as const,
			severity: "INFO" as const,
			entity_name: "hub_account",
			entity_role: "hub" as const,
			title: "Hub key grain locked at seal",
			summary: "hub_account BK cannot change post-seal.",
			recommended_action: "Confirm BK stability before seal.",
		};

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			requestedUrls.push(url);
			const isCommit = url.includes("kind=COMMITMENT");
			return new Response(
				JSON.stringify({
					report: mkConstraintsReport(),
					items: [isCommit ? commitItem : riskItem],
					page: { limit: 50, offset: 0, total: 1, has_more: false },
					freshness: mkFreshness(),
				} satisfies VaultConstraintsResp),
			);
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-v2/vault?tab=constraints",
		});

		const focused: string[] = [];
		const m = mount(
			createElement(VaultConstraintsTab, {
				projectId: "p-v2",
				onFocusEntity: (e) => focused.push(e),
			}),
		);
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Single-active satellite fanout",
				),
			);
			const txt = m.container.textContent ?? "";
			expect(txt).toContain("AI Advisory (Opt-In)");
			expect(txt).toContain("AVAILABLE");
			expect(txt).toContain("NEEDS_STEER (88/100)");
			expect(txt).toContain("BRK-02");
			expect(txt).toContain("EVO-01");
			expect(txt).toContain("Additive Satellite Split");

			// Toggle Pre-Seal Commitments and apply domain/severity/q filters
			const commitBtn = findBtn(m.container, "Pre-Seal Commitments (1)");
			expect(commitBtn?.getAttribute("aria-pressed")).toBe("false");
			flushSync(() => commitBtn?.click());
			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Hub key grain locked at seal",
				),
			);
			expect(useProjectStore.getState().currentUrl).toContain(
				"kind=COMMITMENT",
			);

			const domainSel = m.container.querySelector(
				'select[aria-label="Filter constraint domain"]',
			) as unknown as HTMLSelectElement;
			const sevSel = m.container.querySelector(
				'select[aria-label="Filter constraint severity"]',
			) as unknown as HTMLSelectElement;
			const qInput = m.container.querySelector(
				'input[aria-label="Search constraints"]',
			) as unknown as HTMLInputElement;
			flushSync(() => {
				setNativeValue(domainSel, "HUB_IDENTITY_KEYS");
				setNativeValue(sevSel, "HIGH");
				setNativeValue(qInput, "account");
			});
			await flushUntil(() =>
				requestedUrls.some(
					(u) =>
						u.includes("domain=HUB_IDENTITY_KEYS") &&
						u.includes("severity=HIGH") &&
						u.includes("q=account"),
				),
			);
			const cur = useProjectStore.getState().currentUrl;
			expect(cur).toContain("domain=HUB_IDENTITY_KEYS");
			expect(cur).toContain("severity=HIGH");
			expect(cur).toContain("q=account");

			// Deep-link from AI Advisory panel + WCAG var(--primary-ink) pill link contrast
			const advisoryLink = m.container.querySelector(
				'section[aria-label="AI Advisory Opt-In Horizon Review"] a[href*="focus_entity=hub_account"]',
			) as unknown as HTMLAnchorElement | null;
			expect(advisoryLink).toBeTruthy();
			expect(advisoryLink?.style.color).toBe("var(--primary-ink)");
			expect(advisoryLink?.parentElement?.textContent).toContain(
				"SET_BKCC hub_account",
			);
			flushSync(() => advisoryLink?.click());
			expect(focused).toEqual(["hub_account"]);
		} finally {
			m.unmount();
		}
	});

	test("VaultReadinessHeader clears stale state on project switch or !hasVaultIr, and maps PROVISIONAL_F to pill-err", async () => {
		expect(gradePillClass("PROVISIONAL_F")).toBe("pill-err");
		expect(gradePillClass("F")).toBe("pill-err");
		expect(gradePillClass("PROVISIONAL_C")).toBe("pill-warn");
		expect(gradePillClass("A")).toBe("pill-ok");

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/projects/p-a/vault/score")) {
				return new Response(
					JSON.stringify({
						report: mkScoreReport({ overall_score: 81, grade: "B" }),
						entity_items: [],
						page: { limit: 1, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultScoreResp),
				);
			}
			if (url.includes("/projects/p-a/vault/constraints")) {
				return new Response(
					JSON.stringify({
						report: mkConstraintsReport({ risk_count: 3 }),
						items: [],
						page: { limit: 1, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultConstraintsResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as Element);
		try {
			flushSync(() =>
				root.render(
					createElement(VaultReadinessHeader, {
						projectId: "p-a",
						hasVaultIr: true,
					}),
				),
			);
			await flushUntil(() =>
				(container.textContent ?? "").includes("Score: 81 / 100"),
			);
			expect(container.textContent).toContain("3 RISK");

			// Switch to project p-b without Vault IR -> stale p-a scores must clear immediately
			flushSync(() =>
				root.render(
					createElement(VaultReadinessHeader, {
						projectId: "p-b",
						hasVaultIr: false,
					}),
				),
			);
			expect(container.textContent ?? "").toBe("");
		} finally {
			flushSync(() => root.unmount());
			container.remove();
		}
	});

	test("VaultScoreTab handles raw_score_before_waivers=null on ignore_waivers=true, omits verification filter, and filters partial entity substrings client-side", async () => {
		const scoreUrls: string[] = [];
		const baseReport = mkScoreReport();
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			scoreUrls.push(url);
			const ignore = url.includes("ignore_waivers=true");
			const report = ignore
				? mkScoreReport({
						overall_score: 64,
						raw_score_before_waivers: null,
						waived_count: 0,
						accepted_count: 0,
					})
				: baseReport;
			return new Response(
				JSON.stringify({
					report,
					entity_items: report.entity_scores,
					page: { limit: 50, offset: 0, total: 2, has_more: false },
					freshness: mkFreshness(),
				} satisfies VaultScoreResp),
			);
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultScoreTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);

			// Pillar 6 verification must not offer Filter Entities or appear in entity pillar select
			const pillarOptValues = Array.from(
				m.container.querySelectorAll(
					'select[aria-label="Filter score by pillar"] option',
				),
			).map((o) => (o as unknown as HTMLOptionElement).value);
			expect(pillarOptValues).not.toContain("verification");
			expect(m.container.textContent).toContain("Vault-wide gate");
			const filterEntBtns = Array.from(
				m.container.querySelectorAll("button"),
			).filter((b) => b.textContent?.includes("Filter Entities"));
			expect(filterEntBtns.length).toBe(5);

			// Partial entity substring search filters locally without sending ?entity=hub
			const entInput = m.container.querySelector(
				'input[aria-label="Filter entities by name"]',
			) as unknown as HTMLInputElement;
			flushSync(() => setNativeValue(entInput, "hub"));
			await flush();
			expect(m.container.textContent).toContain("hub_account");
			expect(m.container.textContent).not.toContain("sat_account_profile");
			expect(scoreUrls.some((u) => u.includes("entity=hub"))).toBe(false);

			// Toggle ignore_waivers=true returning raw_score_before_waivers=null hides Raw pill cleanly
			flushSync(() => findBtn(m.container, "Compare Raw")?.click());
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("Overall: 64 / 100"),
			);
			expect(scoreUrls.some((u) => u.includes("ignore_waivers=true"))).toBe(
				true,
			);
			expect(m.container.textContent).toContain("Overall: 64 / 100");
			expect(m.container.textContent).not.toContain("Raw before waivers:");
			expect(m.container.textContent).not.toContain("null");
		} finally {
			m.unmount();
		}
	});

	test("VaultConstraintsTab syncs external URL navigation, uses exact entity select, and renders unique Bucket-A chip keys", async () => {
		const requestedUrls: string[] = [];
		const baseReport = mkConstraintsReport({
			findings: [
				{
					finding_id: "r-1",
					rule_id: "CON-SAT-001",
					kind: "RISK",
					domain: "SATELLITE_GRANULARITY_HISTORY",
					defect_family: "SINGLE_ACTIVE_SAT",
					blast_radius: "NEW_STRUCTURE_REQUIRED",
					severity: "HIGH",
					entity_name: "sat_account_profile",
					entity_role: "sat",
					signal_source: "ontology",
					title: "Single-active satellite fanout",
					summary: "High-churn attributes share one satellite.",
					breaking_business_shape: "Mixed rate of change",
					impact: "Write amplification",
					recommended_action: "Split volatile attributes.",
					governance_status: "ACTIVE",
				},
				{
					finding_id: "c-1",
					rule_id: "CON-HUB-001",
					kind: "COMMITMENT",
					domain: "HUB_IDENTITY_KEYS",
					defect_family: "HUB_KEY_TIER",
					blast_radius: "IRREVERSIBLE_REKEY",
					severity: "INFO",
					entity_name: "hub_account",
					entity_role: "hub",
					signal_source: "ontology",
					title: "Hub key grain locked at seal",
					summary: "hub_account BK cannot change post-seal.",
					breaking_business_shape: "Feed replay",
					impact: "Rekey required",
					recommended_action: "Confirm BK stability before seal.",
					governance_status: "ACTIVE",
				},
			],
			horizon_summary: {
				status: "AVAILABLE",
				run_id: "run6-1",
				verdict: {
					score: 88,
					classification: "NEEDS_STEER",
					absorbed_natively: ["BRK-01"],
					bucket_a_ops: [
						{
							operator: "SET_BKCC",
							target_hub: "hub_account",
							source_column: "col_a",
							params: {},
						},
						{
							operator: "SET_BKCC",
							target_hub: "hub_account",
							source_column: "col_b",
							params: {},
						},
					],
					bucket_b_questions: [],
					bucket_c_watchlist: [],
				},
			},
		});

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			requestedUrls.push(url);
			return new Response(
				JSON.stringify({
					report: baseReport,
					items: baseReport.findings.filter((f) =>
						url.includes("kind=COMMITMENT")
							? f.kind === "COMMITMENT"
							: f.kind === "RISK",
					),
					page: { limit: 50, offset: 0, total: 1, has_more: false },
					freshness: mkFreshness(),
				} satisfies VaultConstraintsResp),
			);
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/p-v2/vault?tab=constraints&wave_id=wave-2",
		});

		const m = mount(createElement(VaultConstraintsTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Single-active satellite fanout",
				),
			);

			// Two Bucket-A chips with same operator & target_hub both render cleanly
			const advisoryLinks = m.container.querySelectorAll(
				'section[aria-label="AI Advisory Opt-In Horizon Review"] a[href*="focus_entity=hub_account"]',
			);
			expect(advisoryLinks.length).toBe(2);

			// Exact entity select populates from report.findings and preserves wave_id in URL
			const entSel = m.container.querySelector(
				'select[aria-label="Filter by entity name"]',
			) as unknown as HTMLSelectElement;
			expect(Array.from(entSel.options).map((o) => o.value)).toEqual([
				"",
				"hub_account",
				"sat_account_profile",
			]);
			flushSync(() => setNativeValue(entSel, "hub_account"));
			await flushUntil(() =>
				requestedUrls.some((u) => u.includes("entity=hub_account")),
			);
			expect(useProjectStore.getState().currentUrl).toContain("wave_id=wave-2");
			expect(useProjectStore.getState().currentUrl).toContain(
				"entity=hub_account",
			);

			// External URL update (e.g. Back/Forward popstate) syncs local filter state
			flushSync(() => {
				useProjectStore
					.getState()
					.navigate(
						"/projects/p-v2/vault?tab=constraints&kind=COMMITMENT&domain=HUB_IDENTITY_KEYS",
						{ bypassDirtyGuard: true },
					);
			});
			await flushUntil(() =>
				requestedUrls.some(
					(u) =>
						u.includes("kind=COMMITMENT") &&
						u.includes("domain=HUB_IDENTITY_KEYS"),
				),
			);
			expect(
				findBtn(m.container, "Pre-Seal Commitments (1)")?.getAttribute(
					"aria-pressed",
				),
			).toBe("true");
		} finally {
			m.unmount();
		}
	});

	test("FORBIDDEN_GUIDED_JARGON matches CON-HUB/LNK/SAT/TYP codes", () => {
		expect(FORBIDDEN_GUIDED_JARGON.test("Rule CON-HUB-001 failed")).toBe(true);
		expect(FORBIDDEN_GUIDED_JARGON.test("Rule CON-LNK-002 failed")).toBe(true);
		expect(FORBIDDEN_GUIDED_JARGON.test("Rule CON-SAT-003 failed")).toBe(true);
		expect(FORBIDDEN_GUIDED_JARGON.test("Rule CON-TYP-001 failed")).toBe(true);
		expect(
			FORBIDDEN_GUIDED_JARGON.test("Account Hub uses an immutable key."),
		).toBe(false);
	});
});

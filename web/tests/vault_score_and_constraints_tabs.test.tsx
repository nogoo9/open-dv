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
const { VaultHorizonAdvisoriesPanel } = await import(
	"../src/components/VaultHorizonAdvisoriesPanel"
);
const { VaultPreSealBriefPanel } = await import(
	"../src/components/VaultPreSealBriefPanel"
);
const { VaultReadinessHeader } = await import(
	"../src/components/VaultReadinessHeader"
);
const { VaultScoreTab } = await import("../src/components/VaultScoreTab");
const { VaultModelPage } = await import("../src/pages/VaultModelPage");
const { useProjectStore } = await import("../src/store/projectStore");

import type {
	ConstraintsReport,
	HorizonAssumptionSpec,
	PreSealBriefResp,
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
			promoted_rejected_count: 0,
			entity_coverage_ratio: 1.0,
			compaction_applied: false,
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
	el: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement,
	val: string,
) => {
	const proto =
		el.tagName === "SELECT"
			? win.HTMLSelectElement.prototype
			: el.tagName === "TEXTAREA"
				? win.HTMLTextAreaElement.prototype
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
					promoted_rejected_count: 0,
					entity_coverage_ratio: 1.0,
					compaction_applied: false,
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

describe("Phase 2D Pre-Seal Brief & Horizon Ratification", () => {
	test("VaultScoreTab generates and refreshes opt-in Pre-Seal Brief with narrative, cache_status, and telemetry", async () => {
		const briefBodies: unknown[] = [];
		let callCount = 0;
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/vault/score/brief")) {
				callCount += 1;
				briefBodies.push(init?.body ? JSON.parse(String(init.body)) : null);
				const resp: PreSealBriefResp = {
					project_id: "p-v2",
					wave_id: "wave-1",
					cache_key: "ck-1",
					cache_status: callCount === 1 ? "miss" : "hit",
					generated_at: "2026-12-15T20:00:00Z",
					executive_summary:
						"Vault score is 72/100; address sequential Hub key before sealing.",
					top_risks_explained: [
						"hub_account uses sequential surrogate key (CON-HUB-003).",
					],
					tradeoff_notes: [
						"Two accepted assumptions reduce non-blocking volatility deductions.",
					],
					recommended_actions: [
						"Promote natural account number to hub_account business key.",
					],
					telemetry: {
						provider: "claude",
						model_id: "claude-sonnet-4-5",
						tokens_used: 1420,
						elapsed_ms: 830,
					},
				};
				return new Response(JSON.stringify(resp));
			}
			if (url.includes("/vault/score")) {
				const report = mkScoreReport();
				return new Response(
					JSON.stringify({
						report,
						entity_items: report.entity_scores,
						page: { limit: 50, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultScoreResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultScoreTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			const genBtn = findBtn(
				m.container,
				"Generate Pre-Seal Brief (Uses LLM · Budgeted)",
			);
			expect(genBtn).toBeTruthy();
			flushSync(() => genBtn?.click());

			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Vault score is 72/100; address sequential Hub key before sealing.",
				),
			);
			const txt = m.container.textContent ?? "";
			expect(txt).toContain(
				"hub_account uses sequential surrogate key (CON-HUB-003).",
			);
			expect(txt).toContain(
				"Two accepted assumptions reduce non-blocking volatility deductions.",
			);
			expect(txt).toContain(
				"Promote natural account number to hub_account business key.",
			);
			expect(txt).toContain("cache: miss");
			expect(txt).toContain("provider: claude");
			expect(txt).toContain("model: claude-sonnet-4-5");
			expect(txt).toContain("1420 tokens");
			expect(txt).toContain("830 ms");
			expect(briefBodies[0]).toEqual({ force_refresh: false });

			const refreshBtn = findBtn(m.container, "Refresh Brief");
			expect(refreshBtn).toBeTruthy();
			flushSync(() => refreshBtn?.click());
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("cache: hit"),
			);
			expect(briefBodies[1]).toEqual({ force_refresh: true });
		} finally {
			m.unmount();
		}
	});

	test("VaultScoreTab renders inline role=alert banner on 422 AGENT_NOT_CONFIGURED", async () => {
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/vault/score/brief")) {
				return new Response(
					JSON.stringify({
						error_code: "AGENT_NOT_CONFIGURED",
						status: 422,
						title: "Agent Not Configured",
						detail: "No LLM harness provider configured for Pre-Seal Brief.",
					}),
					{ status: 422 },
				);
			}
			if (url.includes("/vault/score")) {
				const report = mkScoreReport();
				return new Response(
					JSON.stringify({
						report,
						entity_items: report.entity_scores,
						page: { limit: 50, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultScoreResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultScoreTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			flushSync(() => findBtn(m.container, "Generate Pre-Seal Brief")?.click());
			await flushUntil(
				() => m.container.querySelector('[role="alert"]') !== null,
			);
			const alertText =
				m.container.querySelector('[role="alert"]')?.textContent ?? "";
			expect(alertText).toContain("AGENT_NOT_CONFIGURED");
			expect(alertText).toContain(
				"No LLM harness provider configured for Pre-Seal Brief.",
			);
			expect(alertText).toContain("Settings");
		} finally {
			m.unmount();
		}
	});

	test("VaultConstraintsTab renders promoted V8 constraints, pre-fills & submits ratification, and triggers refresh", async () => {
		let constraintsFetches = 0;
		let refreshCallbacks = 0;
		const ratifyBodies: unknown[] = [];
		const focused: string[] = [];

		const reportWithPromoted = mkConstraintsReport({
			horizon_summary: {
				status: "AVAILABLE",
				run_id: "run6-1",
				verdict: mkConstraintsReport().horizon_summary.verdict,
				promoted_constraints: [
					{
						finding_id: "prom-1",
						title: "Custodian feed lacks sub-account split",
						blast_radius: "NEW_STRUCTURE_REQUIRED",
						severity: "HIGH",
						brk_code: "BRK-04",
						anchor_kind: "citation",
						citation_doc_id: "custody-policy-pdf",
						citation_page: 7,
						citation_quote: "Sub-accounts settle independently overnight.",
						entity_name: "sat_account_profile",
						rationale: "Overnight settlement implies separate satellite grain.",
					},
				],
			},
		});

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/vault/horizon/ratify")) {
				ratifyBodies.push(init?.body ? JSON.parse(String(init.body)) : null);
				const spec: HorizonAssumptionSpec = {
					assumption_id: "ha-1",
					brk_code: "BRK-04",
					entity_names: ["sat_account_profile", "hub_account"],
					notes: "Accepted overnight batch granularity for Wave 1.",
					steward_decision: "ACCEPT",
					title: "Accepted BRK-04 trade-off",
				};
				return new Response(JSON.stringify(spec), { status: 201 });
			}
			if (url.includes("/vault/constraints")) {
				constraintsFetches += 1;
				return new Response(
					JSON.stringify({
						report: reportWithPromoted,
						items: [],
						page: { limit: 50, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultConstraintsResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject({ open_wave_id: "wave-1" }),
			currentUrl: "/projects/p-v2/vault?tab=constraints",
		});

		const m = mount(
			createElement(VaultConstraintsTab, {
				projectId: "p-v2",
				onFocusEntity: (e) => focused.push(e),
				onRefresh: () => {
					refreshCallbacks += 1;
				},
			}),
		);
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes(
					"Custodian feed lacks sub-account split",
				),
			);
			const advisory = m.container.querySelector(
				'section[aria-label="AI Advisory Opt-In Horizon Review"]',
			);
			expect(advisory).toBeTruthy();
			const advTxt = advisory?.textContent ?? "";
			expect(advTxt).toContain("NEW_STRUCTURE_REQUIRED");
			expect(advTxt).toContain("HIGH");
			expect(advTxt).toContain("BRK-04");
			expect(advTxt).toContain("citation");
			expect(advTxt).toContain("custody-policy-pdf p.7");
			expect(advTxt).toContain(
				"Overnight settlement implies separate satellite grain.",
			);

			const entLink = advisory?.querySelector(
				'a[href*="focus_entity=sat_account_profile"]',
			) as unknown as HTMLAnchorElement | null;
			expect(entLink).toBeTruthy();
			flushSync(() => entLink?.click());
			expect(focused).toEqual(["sat_account_profile"]);

			// Click row "Ratify Trade-Off" button to pre-fill brk_code and entity_names
			const prefillBtn = findBtn(m.container, "Ratify Trade-Off");
			expect(prefillBtn).toBeTruthy();
			flushSync(() => prefillBtn?.click());

			const brkSel = m.container.querySelector(
				'select[aria-label="Breaking change code"]',
			) as unknown as HTMLSelectElement;
			expect(brkSel.value).toBe("BRK-04");

			// Also manually toggle hub_account checkbox and fill notes
			const checkboxes = Array.from(
				m.container.querySelectorAll(
					'form[aria-label="Ratify Accepted Trade-Off"] input[type="checkbox"]',
				),
			) as unknown as HTMLInputElement[];
			const hubCb = checkboxes.find((cb) =>
				cb.parentElement?.textContent?.includes("hub_account"),
			);
			expect(hubCb).toBeTruthy();
			flushSync(() => hubCb?.click());

			const notesBox = m.container.querySelector(
				'textarea[aria-label="Ratification notes"]',
			) as unknown as HTMLTextAreaElement;
			flushSync(() =>
				setNativeValue(
					notesBox,
					"Accepted overnight batch granularity for Wave 1.",
				),
			);

			const fetchesBefore = constraintsFetches;
			const submitBtn = findBtn(m.container, "Ratify Accepted Trade-Off");
			flushSync(() => submitBtn?.click());

			await flushUntil(() => ratifyBodies.length === 1);
			expect(ratifyBodies[0]).toEqual({
				action: "accept",
				entity_names: ["sat_account_profile", "hub_account"],
				brk_code: "BRK-04",
				notes: "Accepted overnight batch granularity for Wave 1.",
				wave_id: "wave-1",
			});
			await flushUntil(() => constraintsFetches > fetchesBefore);
			expect(refreshCallbacks).toBe(1);
			expect(m.container.textContent).toContain("Ratified BRK-04");
		} finally {
			m.unmount();
		}
	});

	test("VaultConstraintsTab displays inline role=alert banners on 409 WAVE_SEALED and 409 PROJECT_JOB_ACTIVE", async () => {
		let mode: "WAVE_SEALED" | "PROJECT_JOB_ACTIVE" = "WAVE_SEALED";
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/vault/horizon/ratify")) {
				const detail =
					mode === "WAVE_SEALED"
						? "Wave 'wave-1' is already sealed."
						: "Project 'p-v2' has an active job lease.";
				return new Response(
					JSON.stringify({
						error_code: mode,
						status: 409,
						title: mode,
						detail,
					}),
					{ status: 409 },
				);
			}
			if (url.includes("/vault/constraints")) {
				return new Response(
					JSON.stringify({
						report: mkConstraintsReport(),
						items: [],
						page: { limit: 50, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultConstraintsResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultConstraintsTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("Ratify Accepted Trade-Off"),
			);

			flushSync(() =>
				findBtn(m.container, "Ratify Accepted Trade-Off")?.click(),
			);
			await flushUntil(() =>
				(
					m.container.querySelector('[role="alert"]')?.textContent ?? ""
				).includes("WAVE_SEALED"),
			);
			expect(
				m.container.querySelector('[role="alert"]')?.textContent,
			).toContain("Wave 'wave-1' is already sealed.");

			mode = "PROJECT_JOB_ACTIVE";
			flushSync(() =>
				findBtn(m.container, "Ratify Accepted Trade-Off")?.click(),
			);
			await flushUntil(() =>
				(
					m.container.querySelector('[role="alert"]')?.textContent ?? ""
				).includes("PROJECT_JOB_ACTIVE"),
			);
			expect(
				m.container.querySelector('[role="alert"]')?.textContent,
			).toContain("Project 'p-v2' has an active job lease.");
		} finally {
			m.unmount();
		}
	});

	test("VaultScoreTab & VaultPreSealBriefPanel render cache_status=bypass, 422 DRIVER_MISSING, and reset brief on irSha256 change", async () => {
		let mode: "bypass" | "driver_missing" = "bypass";
		let currentIrSha = "sha-ir-1";

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/vault/score/brief")) {
				if (mode === "driver_missing") {
					return new Response(
						JSON.stringify({
							error_code: "DRIVER_MISSING",
							status: 422,
							title: "Driver Missing",
							detail: "Configured CLI driver is not installed on PATH.",
						}),
						{ status: 422 },
					);
				}
				return new Response(
					JSON.stringify({
						project_id: "p-v2",
						wave_id: "wave-1",
						cache_key: "ck-bypass",
						cache_status: "bypass",
						generated_at: "2026-12-15T20:05:00Z",
						executive_summary: "Bypass brief summary for wave-1.",
						top_risks_explained: ["Risk A"],
						tradeoff_notes: [],
						recommended_actions: ["Action A"],
						telemetry: {
							provider: "claude",
							model_id: "claude-sonnet-4-5",
							tokens_used: 900,
							elapsed_ms: 410,
						},
					} satisfies PreSealBriefResp),
				);
			}
			if (url.includes("/vault/score")) {
				const report = mkScoreReport({ ir_sha256: currentIrSha });
				return new Response(
					JSON.stringify({
						report,
						entity_items: report.entity_scores,
						page: { limit: 50, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultScoreResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultScoreTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("hub_account"),
			);
			flushSync(() => findBtn(m.container, "Generate Pre-Seal Brief")?.click());
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("cache: bypass"),
			);
			expect(m.container.textContent).toContain(
				"Bypass brief summary for wave-1.",
			);
			expect(findBtn(m.container, "Refresh Brief")).toBeTruthy();

			// Changing ir_sha256 resets stale brief back to initial generate button
			currentIrSha = "sha-ir-2";
			flushSync(() => useProjectStore.getState().bumpVisibilityRefresh());
			await flushUntil(
				() => !(m.container.textContent ?? "").includes("cache: bypass"),
			);
			expect(
				findBtn(m.container, "Generate Pre-Seal Brief (Uses LLM · Budgeted)"),
			).toBeTruthy();

			// 422 DRIVER_MISSING shows inline role=alert banner with driver hint
			mode = "driver_missing";
			flushSync(() => findBtn(m.container, "Generate Pre-Seal Brief")?.click());
			await flushUntil(
				() => m.container.querySelector('[role="alert"]') !== null,
			);
			const alertTxt =
				m.container.querySelector('[role="alert"]')?.textContent ?? "";
			expect(alertTxt).toContain("DRIVER_MISSING");
			expect(alertTxt).toContain("driver/CLI");
		} finally {
			m.unmount();
		}
	});

	test("VaultConstraintsTab displays 400 SYNTAX_INVALID_ARGUMENT banner on ratify & renders Nit 1/2 badges/labels", async () => {
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/vault/horizon/ratify")) {
				return new Response(
					JSON.stringify({
						error_code: "SYNTAX_INVALID_ARGUMENT",
						status: 400,
						title: "Invalid Argument",
						detail: "Notes must not exceed schema constraints.",
					}),
					{ status: 400 },
				);
			}
			if (url.includes("/vault/constraints")) {
				const report = mkConstraintsReport({
					horizon_summary: {
						status: "AVAILABLE",
						run_id: "run6-1",
						verdict: {
							score: 85,
							classification: "NEEDS_STEER",
							promoted_rejected_count: 0,
							entity_coverage_ratio: 1.0,
							compaction_applied: false,
							absorbed_natively: [],
							bucket_a_ops: [],
							bucket_b_questions: [
								{
									question_id: "hq-b",
									brk_code: "BRK-05",
									title: "Temporal alignment",
									prompt: "Confirm link grain.",
									impact_summary: "Impacts link_trade.",
									entity_names: ["lnk_trade"],
									options: [],
								},
							],
							bucket_c_watchlist: ["Watch feed A", "Watch feed A"],
						},
						promoted_constraints: [
							{
								finding_id: "prom-dup",
								title: "Vault-wide attribute drift",
								blast_radius: "ADDITIVE_MITIGABLE",
								severity: "MEDIUM",
								brk_code: "BRK-05",
								anchor_kind: "ontology_concept",
								entity_name: null,
								attribute_name: "settlement_ccy",
								concept_uri: "fibo:Currency",
								relationship_uri: "fibo:hasCurrency",
								rationale: "Currency representation differs.",
							},
							{
								finding_id: "prom-dup",
								title: "Vault-wide attribute drift duplicate",
								blast_radius: "ADDITIVE_MITIGABLE",
								severity: "MEDIUM",
								brk_code: "BRK-05",
								anchor_kind: "ontology_concept",
								entity_name: null,
								attribute_name: "settlement_ccy",
								rationale: "Duplicate row check.",
							},
						],
					},
				});
				return new Response(
					JSON.stringify({
						report,
						items: [],
						page: { limit: 50, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultConstraintsResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(createElement(VaultConstraintsTab, { projectId: "p-v2" }));
		try {
			await flushUntil(() =>
				(m.container.textContent ?? "").includes("Vault-wide attribute drift"),
			);
			const txt = m.container.textContent ?? "";
			// Nit 2: entity_names from bucket_b_questions included, legend shows wave-scope hint, null entity_name renders anchor badges
			expect(txt).toContain("lnk_trade");
			expect(txt).toContain("0 selected — applies at wave scope");
			expect(txt).toContain("settlement_ccy");
			expect(txt).toContain("fibo:Currency");
			expect(txt).toContain("fibo:hasCurrency");
			// Nit 1: duplicate watchlist and promoted items render cleanly
			expect(txt).toContain("Vault-wide attribute drift duplicate");

			flushSync(() =>
				findBtn(m.container, "Ratify Accepted Trade-Off")?.click(),
			);
			await flushUntil(() =>
				(
					m.container.querySelector('[role="alert"]')?.textContent ?? ""
				).includes("SYNTAX_INVALID_ARGUMENT"),
			);
			expect(
				m.container.querySelector('[role="alert"]')?.textContent,
			).toContain("Notes must not exceed schema constraints.");
		} finally {
			m.unmount();
		}
	});

	test("?wave_id=w1 query passes wave_id to getVaultScore, getVaultConstraints, brief & ratify, and clears stale data on wave switch", async () => {
		const seenScoreUrls: string[] = [];
		const seenConstUrls: string[] = [];
		const briefBodies: unknown[] = [];
		const ratifyBodies: unknown[] = [];

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/vault/score/brief")) {
				briefBodies.push(init?.body ? JSON.parse(String(init.body)) : null);
				const req = (briefBodies[briefBodies.length - 1] ?? {}) as {
					wave_id?: string;
				};
				return new Response(
					JSON.stringify({
						project_id: "p-v2",
						wave_id: req.wave_id ?? "w1",
						cache_key: "ck-w",
						cache_status: "miss",
						generated_at: "2026-12-15T20:10:00Z",
						executive_summary: `Brief for ${req.wave_id ?? "none"}`,
						top_risks_explained: [],
						tradeoff_notes: [],
						recommended_actions: [],
						telemetry: {
							provider: "claude",
							model_id: "claude-sonnet-4-5",
							tokens_used: 500,
							elapsed_ms: 200,
						},
					} satisfies PreSealBriefResp),
				);
			}
			if (url.includes("/vault/score")) {
				seenScoreUrls.push(url);
				const wave = new URL(url, "http://localhost").searchParams.get(
					"wave_id",
				);
				const report = mkScoreReport({
					overall_score: wave === "w2" ? 91 : 72,
				});
				return new Response(
					JSON.stringify({
						report,
						entity_items: report.entity_scores,
						page: { limit: 50, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultScoreResp),
				);
			}
			if (url.includes("/vault/horizon/ratify")) {
				ratifyBodies.push(init?.body ? JSON.parse(String(init.body)) : null);
				return new Response(
					JSON.stringify({
						assumption_id: "ha-w1",
						brk_code: "BRK-01",
						entity_names: [],
						notes: "Wave 1 note",
						steward_decision: "ACCEPT",
						title: "Accepted BRK-01",
					} satisfies HorizonAssumptionSpec),
					{ status: 201 },
				);
			}
			if (url.includes("/vault/constraints")) {
				seenConstUrls.push(url);
				return new Response(
					JSON.stringify({
						report: mkConstraintsReport(),
						items: [],
						page: { limit: 50, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					} satisfies VaultConstraintsResp),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject({ open_wave_id: "open-fallback" }),
			currentUrl: "/projects/p-v2/vault?tab=score&wave_id=w1",
		});

		const scoreMount = mount(
			createElement(VaultScoreTab, { projectId: "p-v2" }),
		);
		try {
			await flushUntil(() =>
				(scoreMount.container.textContent ?? "").includes("Overall: 72 / 100"),
			);
			expect(seenScoreUrls.some((u) => u.includes("wave_id=w1"))).toBe(true);

			flushSync(() =>
				findBtn(scoreMount.container, "Generate Pre-Seal Brief")?.click(),
			);
			await flushUntil(() =>
				(scoreMount.container.textContent ?? "").includes("Brief for w1"),
			);
			expect(briefBodies[0]).toEqual({ force_refresh: false, wave_id: "w1" });

			// Switch ?wave_id=w1 -> ?wave_id=w2 -> refetches score with wave_id=w2 and clears stale w1 brief
			flushSync(() => {
				useProjectStore
					.getState()
					.navigate("/projects/p-v2/vault?tab=score&wave_id=w2", {
						bypassDirtyGuard: true,
					});
			});
			await flushUntil(() =>
				(scoreMount.container.textContent ?? "").includes("Overall: 91 / 100"),
			);
			expect(seenScoreUrls.some((u) => u.includes("wave_id=w2"))).toBe(true);
			expect(scoreMount.container.textContent).not.toContain("Brief for w1");
		} finally {
			scoreMount.unmount();
		}

		useProjectStore.setState({
			activeProject: mkProject({ open_wave_id: "open-fallback" }),
			currentUrl: "/projects/p-v2/vault?tab=constraints&wave_id=w1",
		});
		const constMount = mount(
			createElement(VaultConstraintsTab, { projectId: "p-v2" }),
		);
		try {
			await flushUntil(() =>
				seenConstUrls.some((u) => u.includes("wave_id=w1")),
			);
			flushSync(() =>
				findBtn(constMount.container, "Ratify Accepted Trade-Off")?.click(),
			);
			await flushUntil(() => ratifyBodies.length === 1);
			expect(ratifyBodies[0]).toMatchObject({ wave_id: "w1" });
		} finally {
			constMount.unmount();
		}
	});

	test("waveId hydration preserves inputs while waveId switch resets brief/ratification state and aborts in-flight requests via AbortSignal", async () => {
		const briefSignals: AbortSignal[] = [];
		const ratifySignals: AbortSignal[] = [];
		let resolveBrief!: (r: Response) => void;
		let resolveRatify!: (r: Response) => void;

		globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
			const url = String(input);
			if (url.includes("/vault/score/brief")) {
				if (init?.signal) briefSignals.push(init.signal);
				return new Promise<Response>((res) => {
					resolveBrief = res;
				});
			}
			if (url.includes("/vault/horizon/ratify")) {
				if (init?.signal) ratifySignals.push(init.signal);
				return new Promise<Response>((res) => {
					resolveRatify = res;
				});
			}
			return Promise.resolve(new Response("{}"));
		}) as unknown as typeof fetch;

		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as Element);
		try {
			// 1. Mount VaultPreSealBriefPanel with waveId=null, trigger brief, switch w1 -> w2 aborts signal & clears state
			flushSync(() =>
				root.render(
					createElement(VaultPreSealBriefPanel, {
						projectId: "p-v2",
						waveId: "w1",
					}),
				),
			);
			flushSync(() => findBtn(container, "Generate Pre-Seal Brief")?.click());
			expect(briefSignals.length).toBe(1);
			expect(briefSignals[0]?.aborted).toBe(false);

			flushSync(() =>
				root.render(
					createElement(VaultPreSealBriefPanel, {
						projectId: "p-v2",
						waveId: "w2",
					}),
				),
			);
			expect(briefSignals[0]?.aborted).toBe(true);
			// Settle old response after abort -> must remain ignored
			resolveBrief(
				new Response(
					JSON.stringify({
						project_id: "p-v2",
						wave_id: "w1",
						cache_key: "ck-stale",
						cache_status: "miss",
						generated_at: "2026-12-15T20:10:00Z",
						executive_summary: "Stale w1 narrative",
						top_risks_explained: [],
						tradeoff_notes: [],
						recommended_actions: [],
						telemetry: {
							provider: "claude",
							model_id: "claude-sonnet-4-5",
							tokens_used: 100,
							elapsed_ms: 50,
						},
					} satisfies PreSealBriefResp),
				),
			);
			await flush();
			expect(container.textContent).not.toContain("Stale w1 narrative");

			// 2. Mount VaultHorizonAdvisoriesPanel with waveId=null, fill notes, hydrate null -> "w1" preserves notes!
			flushSync(() =>
				root.render(
					createElement(VaultHorizonAdvisoriesPanel, {
						projectId: "p-v2",
						entityOptions: ["hub_account"],
						waveId: null,
					}),
				),
			);
			const notesBox = container.querySelector(
				'textarea[aria-label="Ratification notes"]',
			) as unknown as HTMLTextAreaElement;
			flushSync(() => setNativeValue(notesBox, "Draft user note"));
			expect(notesBox.value).toBe("Draft user note");

			flushSync(() =>
				root.render(
					createElement(VaultHorizonAdvisoriesPanel, {
						projectId: "p-v2",
						entityOptions: ["hub_account"],
						waveId: "w1",
					}),
				),
			);
			await flush();
			expect(
				(
					container.querySelector(
						'textarea[aria-label="Ratification notes"]',
					) as unknown as HTMLTextAreaElement
				).value,
			).toBe("Draft user note");

			// Start ratify on w1, then switch w1 -> w2 -> aborts ratify signal and resets notes
			flushSync(() => findBtn(container, "Ratify Accepted Trade-Off")?.click());
			expect(ratifySignals.length).toBe(1);
			expect(ratifySignals[0]?.aborted).toBe(false);

			flushSync(() =>
				root.render(
					createElement(VaultHorizonAdvisoriesPanel, {
						projectId: "p-v2",
						entityOptions: ["hub_account"],
						waveId: "w2",
					}),
				),
			);
			await flushUntil(
				() =>
					(
						container.querySelector(
							'textarea[aria-label="Ratification notes"]',
						) as unknown as HTMLTextAreaElement
					).value === "",
			);
			expect(ratifySignals[0]?.aborted).toBe(true);
			expect(
				(
					container.querySelector(
						'textarea[aria-label="Ratification notes"]',
					) as unknown as HTMLTextAreaElement
				).value,
			).toBe("");

			resolveRatify(
				new Response(
					JSON.stringify({
						assumption_id: "ha-stale",
						brk_code: "BRK-01",
						entity_names: [],
						notes: "Stale",
						steward_decision: "ACCEPT",
						title: "Stale",
					} satisfies HorizonAssumptionSpec),
					{ status: 201 },
				),
			);
			await flush();
			expect(container.textContent).not.toContain("Ratified BRK-01");
		} finally {
			flushSync(() => root.unmount());
			container.remove();
		}
	});

	test("VaultScoreTab renders expandable score guide and hover/expandable explainers for all 6 pillars", async () => {
		const report = mkScoreReport({ overall_score: 86.5, grade: "B" });
		const resp: VaultScoreResp = {
			freshness: mkFreshness(),
			page: { total: 2, limit: 50, offset: 0, has_more: false },
			report,
			entity_items: report.entity_scores,
		};

		globalThis.fetch = ((input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/vault/score")) {
				return Promise.resolve(
					new Response(JSON.stringify(resp), { status: 200 }),
				);
			}
			return Promise.resolve(new Response("{}", { status: 404 }));
		}) as unknown as typeof fetch;

		const container = document.createElement("div");
		document.body.appendChild(container);
		const root = createRoot(container);

		try {
			flushSync(() =>
				root.render(createElement(VaultScoreTab, { projectId: "p-explain" })),
			);
			await flushUntil(() =>
				(container.textContent ?? "").includes("6-Pillar Breakdown"),
			);

			const scoreGuideSummary = Array.from(
				container.querySelectorAll("summary"),
			).find((el) =>
				el.textContent?.includes("How is Model Quality Score calculated"),
			);
			expect(scoreGuideSummary).toBeTruthy();
			const scoreGuideText =
				scoreGuideSummary?.parentElement?.textContent ?? "";
			expect(scoreGuideText).toContain("Blocker -25");
			expect(scoreGuideText).toContain("High -15");
			expect(scoreGuideText).toContain("Medium -8");
			expect(scoreGuideText).toContain("Low -3");
			expect(scoreGuideText).toContain("caps the overall score at 74");
			expect(scoreGuideText).toContain("PROVISIONAL");
			expect(scoreGuideText).toContain("INCOMPLETE");

			const expectedPillarHints = [
				"Explain Structural Purity (25%)",
				"Explain Evolution (25%)",
				"Explain Auditability (15%)",
				"Explain Volatility & Privacy (15%)",
				"Explain Temporal & Query (10%)",
				"Explain Verification (10%)",
			];
			for (const label of expectedPillarHints) {
				expect(
					container.querySelector(`button[aria-label="${label}"]`),
				).toBeTruthy();
			}

			const pillarSummaries = Array.from(
				container.querySelectorAll("summary"),
			).filter((el) =>
				el.textContent?.includes("Why this matters & how it's scored"),
			);
			expect(pillarSummaries).toHaveLength(6);
			for (const summary of pillarSummaries) {
				const detailsText = summary.parentElement?.textContent ?? "";
				expect(detailsText).toContain("Why it matters:");
				expect(detailsText).toContain("How it's scored:");
			}
		} finally {
			flushSync(() => root.unmount());
			container.remove();
		}
	});
});

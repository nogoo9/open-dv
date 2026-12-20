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
	HTMLInputElement: win.HTMLInputElement,
	HTMLTextAreaElement: win.HTMLTextAreaElement,
	HTMLSelectElement: win.HTMLSelectElement,
	HTMLButtonElement: win.HTMLButtonElement,
	HTMLFormElement: win.HTMLFormElement,
	HTMLDialogElement: win.HTMLDialogElement,
	Element: win.Element,
	Node: win.Node,
	Event: win.Event,
	CustomEvent: win.CustomEvent,
	MouseEvent: win.MouseEvent,
	KeyboardEvent: win.KeyboardEvent,
	PopStateEvent: win.PopStateEvent,
	ResizeObserver: StubResizeObserver,
	requestAnimationFrame: stubRaf,
	cancelAnimationFrame: stubCaf,
	IS_REACT_ACT_ENVIRONMENT: true,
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

const React = await import("react");
const { createElement } = React;
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const {
	DISCOVERY_RECENT_ITEMS_CAP,
	createInitialDirtyFlags,
	createInitialOntologyState,
	isTelemetryOnlyStageUpdate,
	mergeMilestoneEvents,
	reduceDiscoveryProgress,
	useProjectStore,
} = await import("../src/store/projectStore");
const {
	GLOSSARY_CARDS_PER_PAGE,
	LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS,
	MAX_GLOSSARY_MANUAL_SYNC_BYTES,
	MAX_INLINE_ALLOWED_VALUES,
	getUtf8ByteLength,
	parseGlossaryYaml,
	reconcileGlossaryLkg,
	summarizePatchOperations,
} = await import("../src/components/glossaryParser");
const { HoldActionBanner } = await import("../src/components/HoldActionBanner");
const { DraftGlossaryPanel, HoldQuestionCard } = await import(
	"../src/components/Step4HoldPanels"
);
const { GlossaryVisualView } = await import(
	"../src/components/GlossaryVisualView"
);
const { YamlCodeEditor } = await import("../src/components/YamlCodeEditor");
const { LiveDiscoveryProgressPanel } = await import(
	"../src/components/LiveDiscoveryProgressPanel"
);
const { BusinessConceptsPage } = await import(
	"../src/pages/BusinessConceptsPage"
);

import type {
	FreshnessEnvelope,
	GlossaryPatchOp,
	OntologyGlossaryResp,
	ProblemDetails,
	ProjectState,
	RunStateResp,
	RunStreamEvent,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkFreshness = (): FreshnessEnvelope => ({
	project_id: "custody-arb",
	wave_id: "wave-1",
	wave_status: "OPEN",
	sources_fingerprint: "fp-1",
	elapsed_ms: 10,
	is_stale: false,
	stale_reasons: [],
	ontology_rev_id: null,
	vault_ir_rev_id: null,
});

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "custody-arb",
	domain_namespace: "custody_ops",
	active_ontology_rev_id: null,
	open_wave_id: null,
	latest_sealed_wave_id: null,
	active_vault_ir_rev_id: null,
	has_active_lease: false,
	source_count: 2,
	table_count: 3,
	created_at: "2026-12-01T00:00:00Z",
	updated_at: "2026-12-01T00:00:00Z",
	settings_snapshot: {
		harness_provider: "agy",
		cegar_policy: "balanced",
		v7_critic_tier: "FRONTIER_CRITIC",
		dbt_sql_dialect: "duckdb",
		discovery_mode: "incremental_new",
		domain_mode: "arbitrary",
		secret_precedence: "store_first",
		proving_sample_rows: 200,
		real_row_proving: true,
		auto_approve_ocr: false,
		max_turns: null,
		max_tokens: null,
		timeout_seconds: null,
	},
	...over,
});

const mkRun = (over: Partial<RunStateResp> = {}): RunStateResp => ({
	run_id: "run4-1",
	project_id: "custody-arb",
	step: "step4",
	status: "HOLD_CHECKPOINTED",
	phase: "glossary_approval",
	attempt: 1,
	last_seq: 3,
	budget_turns_used: 2,
	budget_tokens_used: 1800,
	elapsed_seconds: 9,
	effective_max_turns: 24,
	effective_max_tokens: 300_000,
	effective_timeout_seconds: 600,
	policy: "balanced",
	pending_questions: [],
	...over,
});

const mkStage1BusyProblem = (
	detail = "OCR job running on doc-9",
): ProblemDetails => ({
	type: "urn:opendv:error:project-job-active",
	title: "Stage 1 Processing Active",
	status: 409,
	detail,
	error_code: "PROJECT_JOB_ACTIVE",
	category: "Preconditions",
	waivable: false,
	rationale_required: false,
	instance: null,
	run_id: null,
	diagnostics: [],
	defect_report: null,
	remediation: null,
	context: { reason: "stage1_queue_active", active_job: "ocr_scan" },
});

function mount(node: React.ReactElement) {
	const container = win.document.createElement("div");
	win.document.body.appendChild(container);
	const root = createRoot(container as unknown as Element);
	flushSync(() => root.render(node));
	return {
		container,
		rerender: (next: React.ReactElement) => flushSync(() => root.render(next)),
		unmount: () => {
			flushSync(() => root.unmount());
			container.remove();
		},
	};
}

const flush = (ms = 30) => new Promise((r) => setTimeout(r, ms));
async function flushUntil(pred: () => boolean, maxMs = 800) {
	const deadline = Date.now() + maxMs;
	while (!pred() && Date.now() < deadline) {
		await new Promise((r) => setTimeout(r, 15));
	}
}
type HappyEl = ReturnType<typeof win.document.createElement>;
const findBtn = (root: HappyEl, text: string, exact = false) =>
	Array.from(root.querySelectorAll("button")).find((b) =>
		exact ? b.textContent?.trim() === text : b.textContent?.includes(text),
	) as unknown as HTMLButtonElement | undefined;

const setCtrlVal = (
	el: HTMLInputElement | HTMLTextAreaElement,
	val: string,
) => {
	const isTa =
		"rows" in el ||
		(el as unknown as { tagName: string }).tagName === "TEXTAREA";
	const proto = isTa
		? win.HTMLTextAreaElement.prototype
		: win.HTMLInputElement.prototype;
	Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(el, val);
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
		currentUrl: "/",
		activeProject: null,
		activeStep4Run: null,
		glossaryState: null,
		discoveryProgress: null,
		milestoneEvents: [],
		sseEvents: [],
		lastReceivedSeq: 0,
		sseDisconnected: false,
		sseActiveRunId: null,
		sseBackfillActive: false,
		visibilityRefreshTick: 0,
		stage1QueueActiveDetail: null,
		dirtyFlags: createInitialDirtyFlags(),
		ontologyState: createInitialOntologyState(),
	});
	win.document.body.innerHTML = "";
});

describe("Stage 2 Glossary, Holds, CodeMirror Guard & Telemetry", () => {
	test("HoldActionBanner renders Paused for Review, clarification count, unsaved warning, jump CTA, and Stage 1 409 dismissal without duplicate alert", () => {
		let jumped = 0;
		useProjectStore.setState({
			currentUrl: "/projects/custody-arb/concepts",
			pendingNav: null,
			activeProject: mkProject(),
			activeStep4Run: mkRun({
				status: "HOLD_CHECKPOINTED",
				phase: "glossary_approval",
				pending_questions: [
					{
						question_id: "glossary_approval",
						title: "Approve Draft Glossary",
						concept_name: "Domain Glossary",
						prompt: "Review staged glossary terms",
						impact_if_locked: "Blocks Phase B",
						reversibility: "HIGH_LOCK_IN",
						source_agent: "survey",
						sample_rows: [],
					},
				],
			}),
			glossaryState: {
				status: "DRAFT_PENDING",
				provenance: "none",
				draft_kind: "draft",
				freshness: mkFreshness(),
			},
		});

		const m = mount(
			createElement(HoldActionBanner, {
				projectId: "custody-arb",
				onJumpToHolds: () => {
					jumped += 1;
				},
			}),
		);
		expect(m.container.textContent).toContain("Paused for Review");
		expect(m.container.textContent).toContain(
			"Draft domain glossary ready for review",
		);
		expect(m.container.textContent).toContain("1 pending");
		expect(m.container.textContent).not.toContain("Unsaved edits detected");

		const jumpBtn = findBtn(m.container, "Review in Draft Glossary & Holds");
		expect(jumpBtn).toBeTruthy();
		flushSync(() => jumpBtn?.click());
		expect(jumped).toBe(1);

		// Clarification hold + dirty warning
		flushSync(() => {
			useProjectStore.setState({
				activeStep4Run: mkRun({
					status: "HOLD_CHECKPOINTED",
					phase: "phase_b_discovery",
					pending_questions: [
						{
							question_id: "q-key-1",
							title: "Confirm Account BK",
							concept_name: "Account",
							prompt: "Use acct_id?",
							impact_if_locked: "Locks BK",
							reversibility: "HIGH_LOCK_IN",
							source_agent: "survey",
							sample_rows: [],
						},
						{
							question_id: "q-key-2",
							title: "Confirm Trade BK",
							concept_name: "Trade",
							prompt: "Use trade_ref?",
							impact_if_locked: "Locks BK",
							reversibility: "HIGH_LOCK_IN",
							source_agent: "survey",
							sample_rows: [],
						},
					],
				}),
				ontologyState: {
					...createInitialOntologyState(),
					dirty: true,
					draftChannel: "operations",
				},
				stage1QueueActiveDetail: mkStage1BusyProblem(
					"Uploading large_custody.parquet",
				),
			});
		});
		expect(m.container.textContent).toContain(
			"Clarification needed (2 questions)",
		);
		expect(m.container.textContent).toContain("Unsaved edits detected");
		expect(m.container.textContent).toContain("Stage 1 Active");
		expect(m.container.textContent).toContain(
			"Uploading large_custody.parquet",
		);
		expect(m.container.querySelectorAll('[role="alert"]').length).toBe(0);

		const setupLink = m.container.querySelector(
			'a[href="/projects/custody-arb/setup"]',
		) as unknown as HTMLAnchorElement;
		expect(setupLink).toBeTruthy();
		// With unsaved Stage 2 edits, clicking Open Stage 1 Setup sets pendingNav; confirming navigates cleanly
		flushSync(() => setupLink.click());
		expect(useProjectStore.getState().pendingNav?.to).toBe(
			"/projects/custody-arb/setup",
		);
		flushSync(() => useProjectStore.getState().confirmPendingNav());
		expect(useProjectStore.getState().currentUrl).toBe(
			"/projects/custody-arb/setup",
		);

		// Re-show Stage 1 banner and dismiss without duplicate alert
		flushSync(() =>
			useProjectStore
				.getState()
				.setStage1QueueActiveDetail(
					mkStage1BusyProblem("Uploading large_custody.parquet"),
				),
		);
		const dismissBtn = findBtn(m.container, "Dismiss", true);
		flushSync(() => dismissBtn?.click());
		expect(useProjectStore.getState().stage1QueueActiveDetail).toBeNull();
		expect(m.container.textContent).not.toContain("Stage 1 Active");
		m.unmount();
	});

	test("BusinessConceptsPage suppresses HoldQuestionCard during glossary_approval and routes 409 stage1_queue_active to HoldActionBanner without duplicate alert", async () => {
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.endsWith("/ontology/construct") && init?.method === "POST") {
				return new Response(
					JSON.stringify(mkStage1BusyProblem("Scanning PDF page 4")),
					{
						status: 409,
						headers: { "Content-Type": "application/problem+json" },
					},
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/custody-arb/concepts?tab=holds",
			activeProject: mkProject(),
			activeStep4Run: mkRun({
				status: "HOLD_CHECKPOINTED",
				phase: "glossary_approval",
				pending_questions: [
					{
						question_id: "glossary_approval",
						title: "Approve Draft Glossary",
						concept_name: "Glossary",
						prompt: "Approve glossary",
						impact_if_locked: "Blocks Phase B",
						reversibility: "HIGH_LOCK_IN",
						source_agent: "survey",
						sample_rows: [],
					},
				],
			}),
			glossaryState: {
				status: "DRAFT_PENDING",
				provenance: "none",
				draft_kind: "draft",
				draft_sha256: "sha-draft-1",
				draft_yaml:
					"version: 1\nterms:\n  Account:\n    kind: entity\n    label: Account\n",
				freshness: mkFreshness(),
			},
		});

		const m = mount(createElement(BusinessConceptsPage));
		await flush();

		// HoldQuestionCard must be suppressed for glossary_approval even when pending_questions is non-empty
		expect(m.container.textContent).not.toContain(
			"Submit Answer & Resume Discovery",
		);
		expect(m.container.textContent).toContain("Enterprise Domain Glossary");
		expect(m.container.textContent).toContain("Paused for Review");

		// Trigger 409 stage1_queue_active from Discover Business Concepts -> single HoldActionBanner, 0 role="alert"
		const discoverBtn = findBtn(m.container, "Discover Business Concepts");
		flushSync(() => discoverBtn?.click());
		await flushUntil(
			() => useProjectStore.getState().stage1QueueActiveDetail !== null,
		);
		expect(m.container.textContent).toContain("Stage 1 Active");
		expect(m.container.textContent).toContain("Scanning PDF page 4");
		expect(m.container.querySelectorAll('[role="alert"]').length).toBe(0);

		// Switching to a non-glossary clarification hold shows HoldQuestionCard & tracks step4HoldAnswers
		flushSync(() => {
			useProjectStore.setState({
				activeStep4Run: mkRun({
					status: "HOLD_CHECKPOINTED",
					phase: "phase_b_discovery",
					pending_questions: [
						{
							question_id: "q-pk-1",
							title: "Confirm Account Business Key",
							concept_name: "Account",
							prompt: "Use acct_code as BK?",
							impact_if_locked: "Locks Account BK",
							recommended_answer: "Yes, use acct_code",
							reversibility: "HIGH_LOCK_IN",
							source_agent: "survey",
							sample_rows: [],
						},
					],
				}),
			});
		});
		await flush();
		expect(m.container.textContent).toContain("Confirm Account Business Key");
		expect(m.container.textContent).toContain(
			"Submit Answer & Resume Discovery",
		);

		// Standalone HoldQuestionCard marks step4HoldAnswers dirty on answer change
		const radios = Array.from(
			m.container.querySelectorAll('input[type="radio"]'),
		) as unknown as HTMLInputElement[];
		expect(radios.length).toBe(2);
		flushSync(() => {
			radios[1]?.click();
		});
		expect(useProjectStore.getState().dirtyFlags.step4HoldAnswers).toBe(true);
		m.unmount();

		// Unmount cleanup resets step4HoldAnswers
		expect(useProjectStore.getState().dirtyFlags.step4HoldAnswers).toBe(false);
		expect(typeof HoldQuestionCard).toBe("function");
	});

	test("DraftGlossaryPanel approve() sends approve_patch + draft_yaml:null for unedited patch, edited YAML when modified, and triggers resumed_run_id SSE handoff", async () => {
		const approveBodies: Record<string, unknown>[] = [];
		const fetchedUrls: string[] = [];
		const mergedPreview =
			"version: 1\nterms:\n  Portfolio:\n    kind: entity\n    label: Portfolio\n";

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			fetchedUrls.push(url);
			if (
				url.endsWith("/ontology/glossary/approve") &&
				init?.method === "POST"
			) {
				approveBodies.push(
					JSON.parse(String(init.body)) as Record<string, unknown>,
				);
				return new Response(
					JSON.stringify({
						pinned_revision: {
							revision_id: "gl-rev-2",
							sha256: "sha-pinned-2",
							pinned_at: "2026-12-01T00:05:00Z",
							approved_by: "steward",
							provenance: "local_steward_pinned",
						},
						resumed_run_id: "run4-resumed",
					}),
				);
			}
			if (url.endsWith("/runs/run4-resumed")) {
				return new Response(
					JSON.stringify(
						mkRun({
							run_id: "run4-resumed",
							status: "RUNNING",
							phase: "phase_b_discovery",
						}),
					),
				);
			}
			if (url.includes("/runs/run4-resumed/logs")) {
				return new Response(
					JSON.stringify({ events: [], next_since_seq: null }),
				);
			}
			if (url.includes("/runs/run4-resumed/events")) {
				return new Response("", {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			}
			if (url.endsWith("/ontology/glossary")) {
				return new Response(
					JSON.stringify({
						status: "ACTIVE",
						provenance: "local_steward_pinned",
						active_sha256: "sha-pinned-2",
						active_yaml: mergedPreview,
						freshness: mkFreshness(),
					}),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const patchGlossary: OntologyGlossaryResp = {
			status: "DRAFT_PENDING",
			provenance: "local_steward_pinned",
			active_sha256: "sha-pinned-1",
			draft_kind: "patch",
			draft_sha256: "sha-patch-1",
			draft_merged_preview_yaml: mergedPreview,
			patch_operations: [
				{
					op: "add_term",
					term_id: "Portfolio",
					term_spec: {
						label: "Portfolio",
						definition: "Managed investment portfolio",
						kind: "entity",
					},
				},
			],
			freshness: mkFreshness(),
		};

		useProjectStore.setState({
			activeProject: mkProject(),
			glossaryState: patchGlossary,
		});

		let updatedCalls = 0;
		const m1 = mount(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: patchGlossary,
				onUpdated: async () => {
					updatedCalls += 1;
				},
			}),
		);
		const approveBtn1 = findBtn(m1.container, "Approve & Pin Glossary");
		expect(approveBtn1).toBeTruthy();
		flushSync(() => approveBtn1?.click());
		await flushUntil(() => approveBodies.length === 1 && updatedCalls === 1);

		expect(approveBodies[0]).toEqual({
			expected_draft_sha256: "sha-patch-1",
			approved_by: "steward",
			draft_yaml: null,
			approve_patch: true,
		});
		expect(fetchedUrls.some((u) => u.endsWith("/runs/run4-resumed"))).toBe(
			true,
		);
		expect(
			fetchedUrls.some((u) => u.includes("/runs/run4-resumed/events")),
		).toBe(true);
		expect(useProjectStore.getState().activeStep4Run?.run_id).toBe(
			"run4-resumed",
		);
		expect(
			useProjectStore.getState().visibilityRefreshTick,
		).toBeGreaterThanOrEqual(1);
		m1.unmount();

		// Edited Wave N+1 patch passes edited YAML with approve_patch: true
		const editedYaml = `${mergedPreview}    aliases:\n      - Fund\n`;
		const m2 = mount(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: patchGlossary,
				onUpdated: async () => {},
			}),
		);
		const ta = m2.container.querySelector(
			'textarea[aria-label="Draft glossary YAML"]',
		) as unknown as HTMLTextAreaElement;
		expect(ta).toBeTruthy();
		flushSync(() => setCtrlVal(ta, editedYaml));
		flushSync(() => findBtn(m2.container, "Approve & Pin Glossary")?.click());
		await flushUntil(() => approveBodies.length === 2);

		expect(approveBodies[1]).toEqual({
			expected_draft_sha256: "sha-patch-1",
			approved_by: "steward",
			draft_yaml: editedYaml,
			approve_patch: true,
		});
		m2.unmount();
	});

	test("glossaryParser CST line-mapping, LKG fallback, 512 KiB manual sync, patch cards & <1024px Visual|YAML jump toggle", async () => {
		const sampleYaml = [
			"version: 1",
			"terms:",
			"  Custodian:",
			"    kind: entity",
			"    label: Custodian Bank",
			"    definition: Safekeeping institution",
			"    aliases:",
			"      - Sub-Custodian",
			"  custodian_lei:",
			"    kind: identifier",
			"    label: Custodian LEI",
			"    domain_entity: Custodian",
			"    identifier_scope: GLOBAL",
			"    pattern: '^[A-Z0-9]{20}$'",
			"  settlement_status:",
			"    kind: code",
			"    label: Settlement Status",
			"    domain_entity: Custodian",
			"    allowed_values:",
			"      - SETTLED",
			"      - PENDING",
		].join("\n");

		const parsed = parseGlossaryYaml(sampleYaml);
		expect(parsed.parseError).toBeNull();
		expect(parsed.totalTerms).toBe(3);
		expect(parsed.cards.length).toBe(1);
		expect(parsed.cards[0]?.startLine).toBe(3);
		expect(parsed.cards[0]?.identifiers[0]?.startLine).toBe(9);
		expect(parsed.cards[0]?.codes[0]?.startLine).toBe(15);

		// LKG fallback retains previous valid glossary when edited YAML breaks syntax
		const lkg1 = reconcileGlossaryLkg(null, sampleYaml);
		expect(lkg1.stale).toBe(false);
		expect(lkg1.currentError).toBeNull();

		const brokenYaml = `${sampleYaml}\n  bad_indent:\n    - [unclosed`;
		const lkg2 = reconcileGlossaryLkg(lkg1, brokenYaml);
		expect(lkg2.stale).toBe(true);
		expect(lkg2.currentError?.line).toBeGreaterThan(0);
		expect(lkg2.lastValid.totalTerms).toBe(3);

		// Patch summaries for Add Term / Add Alias / Add Allowed Values
		const patchOps: GlossaryPatchOp[] = [
			{
				op: "add_term",
				term_id: "Custodian",
				term_spec: {
					label: "Custodian Bank",
					definition: "Safekeeping institution",
					kind: "entity",
				},
			},
			{
				op: "add_alias",
				term_id: "Custodian",
				aliases: ["Depositary"],
			},
			{
				op: "add_allowed_values",
				term_id: "settlement_status",
				allowed_values: ["FAILED"],
			},
		];
		const summaries = summarizePatchOperations(patchOps, parsed);
		expect(summaries.map((s) => s.opLabel)).toEqual([
			"Add Term",
			"Add Alias",
			"Add Allowed Values",
		]);
		expect(summaries[0]?.startLine).toBe(3);
		expect(summaries[2]?.startLine).toBe(15);

		// 512 KiB manual-sync threshold pauses auto-sync and updates only on Refresh Visual Preview
		const hugePad = `# ${"x".repeat(MAX_GLOSSARY_MANUAL_SYNC_BYTES + 1024)}\n`;
		const hugeYaml = `${hugePad}${sampleYaml}`;
		expect(getUtf8ByteLength(hugeYaml)).toBeGreaterThan(
			MAX_GLOSSARY_MANUAL_SYNC_BYTES,
		);

		const jumpedLines: number[] = [];
		const bigView = mount(
			createElement(GlossaryVisualView, {
				yamlText: hugeYaml,
				draftKind: "patch",
				patchOperations: patchOps,
				mergedPreviewYaml: sampleYaml,
				onJumpToLine: (ln: number) => jumpedLines.push(ln),
			}),
		);
		expect(bigView.container.textContent).toContain("Glossary exceeds 512 KiB");
		expect(bigView.container.textContent).toContain("0 terms");
		expect(bigView.container.textContent).toContain("Add Term");
		expect(bigView.container.textContent).toContain("Add Alias");
		expect(bigView.container.textContent).toContain("Add Allowed Values");

		const refreshBtn = findBtn(bigView.container, "Refresh Visual Preview");
		expect(refreshBtn).toBeTruthy();
		flushSync(() => refreshBtn?.click());
		expect(bigView.container.textContent).toContain("3 terms");

		const toggleMerged = findBtn(
			bigView.container,
			"Inspect Merged YAML Preview",
		);
		flushSync(() => toggleMerged?.click());
		expect(bigView.container.textContent).toContain(
			"Full Merged Glossary Preview",
		);
		bigView.unmount();

		// Mobile < 1024px Visual | YAML jump toggle inside DraftGlossaryPanel
		const panelGlossary: OntologyGlossaryResp = {
			status: "DRAFT_PENDING",
			provenance: "none",
			draft_kind: "patch",
			draft_sha256: "sha-p2",
			draft_merged_preview_yaml: sampleYaml,
			patch_operations: patchOps,
			freshness: mkFreshness(),
		};
		const panelM = mount(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: panelGlossary,
				onUpdated: async () => {},
			}),
		);
		const split = panelM.container.querySelector(".glossary-split");
		expect(split?.getAttribute("data-mobile-view")).toBe("visual");
		const yamlPane = panelM.container.querySelector(".glossary-pane-yaml");
		expect(yamlPane?.className).toContain("glossary-pane-hidden");

		// Clicking Line 3 -> jumps to line 3 and switches mobile view to YAML
		const jumpLineBtn = findBtn(panelM.container, "Line 3");
		expect(jumpLineBtn).toBeTruthy();
		flushSync(() => jumpLineBtn?.click());
		expect(split?.getAttribute("data-mobile-view")).toBe("yaml");
		const visualPane = panelM.container.querySelector(".glossary-pane-visual");
		expect(visualPane?.className).toContain("glossary-pane-hidden");
		expect(
			panelM.container
				.querySelector('[data-editor-mode="fallback"]')
				?.getAttribute("data-jump-line"),
		).toBe("3");
		panelM.unmount();
	});

	test("<DraftGlossaryPanel> shows bootstrap busy copy, syncs Live Preview immediately on bootstrap/reject, preserves unsaved same-SHA edits, and warns feedback is required", async () => {
		const sampleYaml1 = [
			"version: 1",
			"terms:",
			"  Custodian:",
			"    kind: entity",
			"    label: Custodian",
			"  Trade:",
			"    kind: event",
			"    label: Trade",
			"  Currency:",
			"    kind: code",
			"    label: Currency",
		].join("\n");
		const sampleYaml2 = [
			"version: 1",
			"terms:",
			"  Account:",
			"    kind: entity",
			"    label: Account",
		].join("\n");

		let resolveBootstrap!: () => void;
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = typeof input === "string" ? input : input.toString();
			if (url.includes("/ontology/glossary/bootstrap")) {
				await new Promise<void>((r) => {
					resolveBootstrap = r;
				});
				return new Response(
					JSON.stringify({
						status: "DRAFT_PENDING",
						provenance: "none",
						draft_kind: "draft",
						draft_sha256: "sha-boot-1",
						draft_yaml: sampleYaml1,
						patch_operations: [],
						freshness: mkFreshness(),
					}),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		let currentGlossary: OntologyGlossaryResp = {
			status: "EMPTY",
			provenance: "none",
			freshness: mkFreshness(),
		};
		const emptyPanel = mount(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: currentGlossary,
				onUpdated: async () => {
					currentGlossary = {
						status: "DRAFT_PENDING",
						provenance: "none",
						draft_kind: "draft",
						draft_sha256: "sha-boot-1",
						draft_yaml: sampleYaml1,
						patch_operations: [],
						freshness: mkFreshness(),
					};
				},
			}),
		);
		const bootBtn = findBtn(emptyPanel.container, "Bootstrap Glossary Draft");
		expect(bootBtn).toBeTruthy();
		flushSync(() => bootBtn?.click());
		expect(emptyPanel.container.textContent).toContain(
			"Bootstrapping Glossary Draft…",
		);
		resolveBootstrap();
		await flush(20);

		emptyPanel.rerender(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: currentGlossary,
				onUpdated: async () => {},
			}),
		);
		expect(emptyPanel.container.textContent).toContain("3 terms");
		expect(emptyPanel.container.textContent).not.toContain("0 terms");

		const rejectInput = emptyPanel.container.querySelector(
			'input[aria-label="Rejection feedback"]',
		) as unknown as HTMLInputElement;
		expect(rejectInput?.getAttribute("placeholder")).toBe(
			"Required: describe what to change in this draft...",
		);

		const ta = emptyPanel.container.querySelector(
			'textarea[aria-label="Draft glossary YAML"]',
		) as unknown as HTMLTextAreaElement;
		expect(ta).toBeTruthy();
		const unsavedEdit = `${sampleYaml1}\n# unsaved comment`;
		flushSync(() => setCtrlVal(ta, unsavedEdit));

		// Identical-SHA refresh keeps unsaved user edits intact
		emptyPanel.rerender(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: {
					...currentGlossary,
					freshness: { ...mkFreshness(), elapsed_ms: 99 },
				},
				onUpdated: async () => {},
			}),
		);
		const taAfterSameSha = emptyPanel.container.querySelector(
			'textarea[aria-label="Draft glossary YAML"]',
		) as unknown as HTMLTextAreaElement;
		expect(taAfterSameSha.value).toBe(unsavedEdit);

		// Filter + then Reject regeneration (new draft_sha256) updates immediately and resets filter
		const searchInput = emptyPanel.container.querySelector(
			'input[aria-label="Filter glossary terms"]',
		) as unknown as HTMLInputElement;
		flushSync(() => setCtrlVal(searchInput, "Custodian"));
		expect(
			emptyPanel.container.querySelectorAll("article[data-card-kind]").length,
		).toBe(1);

		emptyPanel.rerender(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: {
					status: "DRAFT_PENDING",
					provenance: "none",
					draft_kind: "draft",
					draft_sha256: "sha-regen-2",
					draft_yaml: sampleYaml2,
					patch_operations: [],
					freshness: mkFreshness(),
				},
				onUpdated: async () => {},
			}),
		);
		expect(emptyPanel.container.textContent).toContain("1 terms");
		expect(
			(
				emptyPanel.container.querySelector(
					'input[aria-label="Filter glossary terms"]',
				) as unknown as HTMLInputElement
			).value,
		).toBe("");
		emptyPanel.unmount();
	});

	test("<YamlCodeEditor> HappyDOM guard renders fallback textarea/pre, handles jumpToLine, Escape isolation, and Ctrl+S save", () => {
		expect("happyDOM" in window).toBe(true);
		const edits: string[] = [];
		let savedCount = 0;

		let parentEsc = false;
		const m = mount(
			createElement(
				"div",
				{
					onKeyDown: (e: React.KeyboardEvent) => {
						if (e.key === "Escape") parentEsc = true;
					},
				},
				createElement(YamlCodeEditor, {
					value: "line1: a\nline2: target_term\nline3: b\n",
					ariaLabel: "Test YAML Editor",
					errorLine: 3,
					jumpToLine: { line: 2, seq: 1 },
					onChange: (v: string) => edits.push(v),
					onSave: () => {
						savedCount += 1;
					},
				}),
			),
		);
		const root = m.container.querySelector(".yaml-code-editor");
		expect(root?.getAttribute("data-editor-mode")).toBe("fallback");
		expect(root?.getAttribute("data-error-line")).toBe("3");
		expect(root?.getAttribute("data-jump-line")).toBe("2");

		const ta = m.container.querySelector(
			'textarea[aria-label="Test YAML Editor"]',
		) as unknown as HTMLTextAreaElement;
		expect(ta).toBeTruthy();
		// Line 2 starts at index 9 ("line1: a\n" = 9 chars) and ends at 27 ("line2: target_term")
		expect(ta.selectionStart).toBe(9);
		expect(ta.selectionEnd).toBe(27);

		ta.dispatchEvent(
			new win.KeyboardEvent("keydown", {
				key: "Escape",
				bubbles: true,
			}) as unknown as Event,
		);
		expect(parentEsc).toBe(false);

		ta.dispatchEvent(
			new win.KeyboardEvent("keydown", {
				key: "s",
				ctrlKey: true,
				bubbles: true,
				cancelable: true,
			}) as unknown as Event,
		);
		expect(savedCount).toBe(1);

		flushSync(() => setCtrlVal(ta, "line1: updated\n"));
		expect(edits).toEqual(["line1: updated\n"]);

		// Read-only mode renders <pre> fallback
		m.rerender(
			createElement(YamlCodeEditor, {
				value: "readonly: true\n",
				readOnly: true,
				ariaLabel: "ReadOnly YAML Editor",
			}),
		);
		expect(
			m.container.querySelector('pre[aria-label="ReadOnly YAML Editor"]')
				?.textContent,
		).toBe("readonly: true\n");
		m.unmount();
	});

	test("RunSlice.discoveryProgress, mergeMilestoneEvents telemetry filtering & 1200ms debounced visibilityRefreshTick", async () => {
		const telemetryEv: RunStreamEvent = {
			run_id: "r4-tel",
			seq: 1,
			step: "step4",
			event_type: "STAGE_UPDATE",
			ts: "2026-12-01T00:00:01Z",
			payload: {
				phase: "phase_b_grounding",
				stage: "Grounding table holdings_13f",
				item_kind: "table",
				item_label: "holdings_13f",
				completed: 1,
				total: 3,
				extracted_terms_count: 5,
				staged_concepts_count: 2,
				recent_items: ["Portfolio", "Security"],
				turns_used: 2,
				tokens_used: 1500,
				refresh_explorer: true,
			},
		};
		const milestoneEv: RunStreamEvent = {
			run_id: "r4-tel",
			seq: 2,
			step: "step4",
			event_type: "STAGE_UPDATE",
			ts: "2026-12-01T00:00:02Z",
			payload: { status: "RUNNING", phase: "phase_b_discovery" },
		};
		expect(isTelemetryOnlyStageUpdate(telemetryEv)).toBe(true);
		expect(isTelemetryOnlyStageUpdate(milestoneEv)).toBe(false);

		const mergedMilestones = mergeMilestoneEvents(
			[],
			[telemetryEv, milestoneEv],
		);
		expect(mergedMilestones.map((e) => e.seq)).toEqual([2]);

		// Recent items ring caps at DISCOVERY_RECENT_ITEMS_CAP (200)
		const bigItems = Array.from({ length: 215 }, (_, i) => `Concept_${i}`);
		const reduced = reduceDiscoveryProgress(null, "r4-tel", {
			phase: "phase_b_discovery",
			stage: "Discovering",
			item_kind: "batch",
			item_label: "batch_1",
			completed: 1,
			total: 2,
			extracted_terms_count: 10,
			staged_concepts_count: 215,
			recent_items: bigItems,
			turns_used: 3,
			tokens_used: 4200,
			refresh_explorer: false,
		});
		expect(reduced.recentItems.length).toBe(DISCOVERY_RECENT_ITEMS_CAP);
		expect(reduced.overflowCount).toBe(15);
		expect(reduced.recentItems[0]).toBe("Concept_15");

		// LiveDiscoveryProgressPanel renders Cold-Start 4-step stepper & telemetry counts
		useProjectStore.setState({
			activeProject: mkProject(),
			activeStep4Run: mkRun({
				run_id: "r4-tel",
				status: "RUNNING",
				phase: "phase_b_discovery",
				budget_turns_used: 3,
				budget_tokens_used: 4200,
			}),
			discoveryProgress: reduced,
			sseEvents: [telemetryEv],
		});
		const panelM = mount(createElement(LiveDiscoveryProgressPanel));
		expect(panelM.container.textContent).toContain("Draft Glossary");
		expect(panelM.container.textContent).toContain("Review & Pin Glossary");
		expect(panelM.container.textContent).toContain("Discover Concepts");
		expect(panelM.container.textContent).toContain("+15 earlier items");
		expect(panelM.container.textContent).toContain("215 staged concepts");
		panelM.unmount();

		// 1200ms debounced visibilityRefreshTick via startRunSse
		const sseBody = [
			`id: 1\nevent: STAGE_UPDATE\ndata: ${JSON.stringify(telemetryEv)}\n\n`,
			`id: 2\nevent: STAGE_UPDATE\ndata: ${JSON.stringify({
				...telemetryEv,
				seq: 2,
				payload: {
					...(telemetryEv.payload as Record<string, unknown>),
					completed: 2,
				},
			})}\n\n`,
		].join("");

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/runs/r4-tel/events")) {
				const stream = new ReadableStream<Uint8Array>({
					start(controller) {
						controller.enqueue(new TextEncoder().encode(sseBody));
						init?.signal?.addEventListener("abort", () => {
							try {
								controller.close();
							} catch {
								/* already closed */
							}
						});
					},
				});
				return new Response(stream, {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			}
			if (url.endsWith("/runs/r4-tel")) {
				return new Response(
					JSON.stringify(
						mkRun({
							run_id: "r4-tel",
							status: "RUNNING",
							phase: "phase_b_grounding",
							last_seq: 2,
						}),
					),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const tickBefore = useProjectStore.getState().visibilityRefreshTick;
		void useProjectStore
			.getState()
			.startRunSse("custody-arb", "r4-tel", "step4", {
				backfillLogs: false,
				initialLastSeq: 0,
			});

		// Wait until SSE frame processed; tick must NOT fire before 1200ms
		await flushUntil(
			() => useProjectStore.getState().discoveryProgress?.completed === 2,
		);
		expect(useProjectStore.getState().milestoneEvents.length).toBe(0);
		expect(useProjectStore.getState().visibilityRefreshTick).toBe(tickBefore);

		// Wait past 1200ms debounce -> coalesced into a single +1 tick
		await flush(1300);
		expect(useProjectStore.getState().visibilityRefreshTick).toBe(
			tickBefore + 1,
		);
		useProjectStore.getState().abortRunSse();
	});

	test("DraftGlossaryPanel shows Bootstrap Glossary Draft only when EMPTY without pending draft, hiding it on DRAFT_PENDING and ACTIVE", () => {
		const emptyGlossary: OntologyGlossaryResp = {
			status: "EMPTY",
			provenance: "none",
			freshness: mkFreshness(),
		};
		const m = mount(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: emptyGlossary,
				onUpdated: async () => {},
			}),
		);
		expect(findBtn(m.container, "Bootstrap Glossary Draft")).toBeTruthy();

		m.rerender(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: {
					status: "DRAFT_PENDING",
					provenance: "none",
					draft_kind: "draft",
					draft_sha256: "sha-draft-1",
					draft_yaml: "version: 1\nterms: {}\n",
					freshness: mkFreshness(),
				},
				onUpdated: async () => {},
			}),
		);
		expect(findBtn(m.container, "Bootstrap Glossary Draft")).toBeUndefined();

		m.rerender(
			createElement(DraftGlossaryPanel, {
				projectId: "custody-arb",
				glossary: {
					status: "ACTIVE",
					provenance: "local_steward_pinned",
					active_sha256: "sha-active-1",
					active_yaml: "version: 1\nterms: {}\n",
					freshness: mkFreshness(),
				},
				onUpdated: async () => {},
			}),
		);
		expect(findBtn(m.container, "Bootstrap Glossary Draft")).toBeUndefined();
		m.unmount();
	});

	test("Large glossary scaling: zero-alloc UTF-8 byte counter, auto-collapse (>40 terms), 25-card pagination, search, kind filter, 8-chip cap, and YamlCodeEditor maxHeight", () => {
		// 1. Zero-allocation UTF-8 byte length parity across ASCII, accented Latin, CJK & emoji
		const samples = ["", "version: 1\nterms: {}\n", "café — 資産管理 📊🔐"];
		for (const s of samples) {
			expect(getUtf8ByteLength(s)).toBe(new TextEncoder().encode(s).byteLength);
		}

		// 2. Build a 60-entity / 180-term glossary (>40 terms, >25 cards) + 15 allowed_values on code term 0
		expect(LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS).toBe(40);
		expect(GLOSSARY_CARDS_PER_PAGE).toBe(25);
		expect(MAX_INLINE_ALLOWED_VALUES).toBe(8);
		const lines: string[] = ["version: 1", "terms:"];
		const manyCodes = Array.from({ length: 15 }, (_, i) => `CODE_${i + 1}`);
		for (let i = 0; i < 60; i++) {
			const eId = `entity_${i}`;
			const isSpecial = i === 42;
			const kind = i === 0 ? "agreement" : "entity";
			lines.push(`  ${eId}:`);
			lines.push(`    kind: ${kind}`);
			lines.push(`    label: Entity ${i}`);
			lines.push(`    definition: Definition for ${eId}`);
			lines.push(`  attr_${i}:`);
			lines.push("    kind: attribute");
			lines.push(
				`    label: ${isSpecial ? "Special Sovereign Attr" : `Attr ${i}`}`,
			);
			lines.push(`    domain_entity: ${eId}`);
			lines.push(
				`    definition: ${isSpecial ? "Special cross-border yield attribute" : `Attr def ${i}`}`,
			);
			lines.push(`  code_${i}:`);
			lines.push("    kind: code");
			lines.push(`    label: Code ${i}`);
			lines.push(`    domain_entity: ${eId}`);
			if (i === 0) {
				lines.push("    allowed_values:");
				for (const c of manyCodes) lines.push(`      - ${c}`);
			} else {
				lines.push("    allowed_values: [YES, NO]");
			}
		}
		const largeYaml = lines.join("\n");

		const jumped: number[] = [];
		const v = mount(
			createElement(GlossaryVisualView, {
				yamlText: largeYaml,
				onJumpToLine: (ln: number) => jumped.push(ln),
			}),
		);
		expect(v.container.textContent).toContain("180 terms");
		expect(v.container.textContent).toContain("Showing 1–25 of 60 cards");
		// Page 1 shows 25 cards, auto-collapsed by default (>40 terms)
		expect(v.container.querySelectorAll("article[data-card-kind]").length).toBe(
			25,
		);
		expect(v.container.textContent).not.toContain("Attr 0");
		expect(v.container.textContent).toContain("1 Attributes · 1 Codes");

		// Expanding card 0 exposes allowed_values capped at 8 + "+7 more" pill
		const exp0 = v.container.querySelector(
			'button[aria-label="Expand Entity 0"]',
		) as unknown as HTMLButtonElement;
		expect(exp0).toBeTruthy();
		flushSync(() => exp0.click());
		expect(v.container.textContent).toContain("CODE_8");
		expect(v.container.textContent).not.toContain("CODE_9");
		expect(v.container.textContent).toContain("+7 more");

		// Next page advances to cards 26–50
		const nextBtn = findBtn(v.container, "Next", true);
		expect(nextBtn).toBeTruthy();
		flushSync(() => nextBtn?.click());
		expect(v.container.textContent).toContain("Showing 26–50 of 60 cards");

		// Search filters across child labels/definitions and auto-expands matched card
		const searchInput = v.container.querySelector(
			'input[aria-label="Filter glossary terms"]',
		) as unknown as HTMLInputElement;
		expect(searchInput).toBeTruthy();
		flushSync(() => setCtrlVal(searchInput, "Sovereign"));
		expect(v.container.querySelectorAll("article[data-card-kind]").length).toBe(
			1,
		);
		expect(v.container.textContent).toContain("Special Sovereign Attr");

		// Clear search & filter by Agreement kind chip
		flushSync(() => setCtrlVal(searchInput, ""));
		const agreementChip = findBtn(v.container, "Agreement (1)");
		expect(agreementChip).toBeTruthy();
		flushSync(() => agreementChip?.click());
		expect(v.container.querySelectorAll("article[data-card-kind]").length).toBe(
			1,
		);
		expect(v.container.textContent).toContain("Entity 0");
		v.unmount();

		// 3. YamlCodeEditor forwards maxHeight onto fallback textarea/pre
		const ed = mount(
			createElement(YamlCodeEditor, {
				value: "version: 1\n",
				ariaLabel: "Bounded YAML",
				maxHeight: "min(68vh, 680px)",
			}),
		);
		const ta = ed.container.querySelector(
			'textarea[aria-label="Bounded YAML"]',
		) as unknown as HTMLTextAreaElement;
		expect(ta.style.maxHeight).toBe("min(68vh, 680px)");
		ed.rerender(
			createElement(YamlCodeEditor, {
				value: "version: 1\n",
				readOnly: true,
				ariaLabel: "Bounded ReadOnly YAML",
				maxHeight: "320px",
			}),
		);
		const pre = ed.container.querySelector(
			'pre[aria-label="Bounded ReadOnly YAML"]',
		) as unknown as HTMLElement;
		expect(pre.style.maxHeight).toBe("320px");
		ed.unmount();
	});

	test("reduceDiscoveryProgress deduplicates replayed items, backfillLogs resets same-run buffers, and mode labels match domain_mode", async () => {
		const base = reduceDiscoveryProgress(null, "r4-dedup", {
			phase: "phase_b_discovery",
			stage: "Discovering",
			item_kind: "batch",
			item_label: "batch_1",
			completed: 1,
			total: 2,
			extracted_terms_count: 2,
			staged_concepts_count: 2,
			recent_items: ["Order", "Customer"],
			turns_used: 1,
			tokens_used: 100,
			refresh_explorer: false,
		});
		const replayed = reduceDiscoveryProgress(base, "r4-dedup", {
			phase: "phase_b_discovery",
			stage: "Discovering",
			item_kind: "batch",
			item_label: "batch_2",
			completed: 2,
			total: 2,
			extracted_terms_count: 3,
			staged_concepts_count: 3,
			recent_items: ["Order", "Customer", "Shipment", "Shipment"],
			turns_used: 2,
			tokens_used: 200,
			refresh_explorer: false,
		});
		expect(replayed.recentItems).toEqual(["Order", "Customer", "Shipment"]);
		expect(replayed.overflowCount).toBe(0);

		// Mode labels distinguish arbitrary vs glossary
		const arbBase = mkProject({ domain_namespace: "smoke_ns" });
		useProjectStore.setState({
			activeProject: {
				...arbBase,
				settings_snapshot: {
					...arbBase.settings_snapshot,
					domain_mode: "arbitrary",
				},
			},
			activeStep4Run: mkRun({ run_id: "r4-mode", status: "RUNNING" }),
			discoveryProgress: replayed,
		});
		const arbM = mount(createElement(LiveDiscoveryProgressPanel));
		expect(arbM.container.textContent).toContain(
			"Arbitrary Cold Start (smoke_ns)",
		);
		expect(arbM.container.textContent).not.toContain("Glossary-Guided");
		arbM.unmount();

		const glBase = mkProject({ domain_namespace: "bank_ns" });
		useProjectStore.setState({
			activeProject: {
				...glBase,
				settings_snapshot: {
					...glBase.settings_snapshot,
					domain_mode: "glossary",
				},
			},
		});
		const glM = mount(createElement(LiveDiscoveryProgressPanel));
		expect(glM.container.textContent).toContain(
			"Enterprise Glossary (bank_ns)",
		);
		glM.unmount();

		// startRunSse with backfillLogs resets same-run discoveryProgress before replaying
		let releaseLogs!: () => void;
		const logGate = new Promise<void>((res) => {
			releaseLogs = res;
		});
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/logs")) {
				await logGate;
				return new Response(
					JSON.stringify({ events: [], next_after_seq: 0, has_more: false }),
					{ headers: { "Content-Type": "application/json" } },
				);
			}
			if (url.includes("/events")) {
				const stream = new ReadableStream<Uint8Array>({
					start(controller) {
						init?.signal?.addEventListener("abort", () => {
							try {
								controller.close();
							} catch {
								/* already closed */
							}
						});
					},
				});
				return new Response(stream, {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			sseActiveRunId: "r4-dedup",
			discoveryProgress: replayed,
			sseEvents: [],
		});
		const ssePromise = useProjectStore
			.getState()
			.startRunSse("custody-arb", "r4-dedup", "step4", {
				backfillLogs: true,
				initialLastSeq: 0,
			});
		expect(useProjectStore.getState().discoveryProgress).toBeNull();
		releaseLogs();
		await new Promise((r) => setTimeout(r, 20));
		useProjectStore.getState().abortRunSse();
		await ssePromise;
	});
});

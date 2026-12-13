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
	countUnsavedOntologyEdits,
	createInitialDirtyFlags,
	createInitialOntologyState,
	useProjectStore,
} = await import("../src/store/projectStore");
const { OntologyExplorerTab } = await import(
	"../src/components/OntologyExplorerTab"
);
const {
	ConceptAttributeInspector,
	buildNextStateWithDescriptionEdit,
	canonicalJson,
	deriveConceptStatusBadges,
	formatLogicalType,
} = await import("../src/components/ConceptAttributeInspector");
const { ViewErrorBoundary } = await import(
	"../src/components/ViewErrorBoundary"
);
const { ExtractedEvidenceTab } = await import(
	"../src/components/ExtractedEvidenceTab"
);
const { ColumnAccountabilityPanel } = await import(
	"../src/components/ColumnAccountabilityPanel"
);
const { BusinessConceptsPage } = await import(
	"../src/pages/BusinessConceptsPage"
);
const {
	describeGroundingPath,
	formatKeyTierLabel,
	formatOpSummary,
	formatOpTooltip,
} = await import("../src/components/ontologyEvidenceHelpers");
const { BipartiteGraphCanvas } = await import(
	"../src/components/BipartiteGraphCanvas"
);
const { buildFocusedConceptGraphSlice } = await import(
	"../src/components/ConnectedConceptsPanel"
);
const { mergeOntologyOpsDeduped, sortOntologyDeltasTopologically } =
	await import("../src/components/ontologyQueueHelpers");

import type {
	ColumnAccountabilityResp,
	FreshnessEnvelope,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	ProjectState,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkFreshness = (revId: string | null = null): FreshnessEnvelope => ({
	project_id: "custody-w1",
	wave_id: "wave-1",
	wave_status: "OPEN",
	sources_fingerprint: "fp-1",
	elapsed_ms: 10,
	is_stale: false,
	stale_reasons: [],
	ontology_rev_id: revId,
	vault_ir_rev_id: null,
});

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "custody-w1",
	domain_namespace: "custody_ops",
	active_ontology_rev_id: null,
	open_wave_id: null,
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

const mkSummary = (
	over: Partial<OntologyConceptSummary> = {},
): OntologyConceptSummary => ({
	concept_uri: "urn:opendv:custody_ops:Account",
	concept_name: "Account",
	key_tier: "TIER_2_ENTERPRISE_SOR",
	grounding_source: "glossary",
	cluster: "Core",
	attr_count: 2,
	rel_count: 0,
	binding_count: 2,
	is_locked: false,
	layer: "committed",
	has_staged_updates: false,
	item_kind: "concept",
	code_count: 0,
	pending_confirmation_count: 0,
	candidate_ids: [],
	source_origin: "structured",
	...over,
});

const mkDetail = (
	summary: OntologyConceptSummary,
	over: Partial<OntologyConceptDetailResp> = {},
): OntologyConceptDetailResp => ({
	summary,
	description: `${summary.concept_name} business definition`,
	synonyms: [],
	attributes: [
		{
			name: "account_id",
			logical_type: "STRING",
			is_business_key: true,
			is_pii: false,
			nullable: false,
			description: "Primary custodian account identifier",
			origin: summary.layer,
		},
		{
			name: "as_of_date",
			logical_type: "DATE",
			is_business_key: true,
			is_pii: false,
			nullable: false,
			description: "Reporting valuation date",
			origin: "staged",
		},
	],
	relationships: [],
	table_bindings: [
		{
			source_id: "src-1",
			table_id: "positions",
			col_name: "acct_id",
			attribute_name: "account_id",
			match_confidence: "exact_column",
		},
		{
			source_id: "src-1",
			table_id: "positions",
			col_name: "val_dt",
			attribute_name: "as_of_date",
			match_confidence: "exact_column",
		},
	],
	document_citations: [],
	neighbor_uris: [],
	scoped_yaml: `concept_name: ${summary.concept_name}\n`,
	candidate_ids: summary.candidate_ids ?? [],
	staged_ops: [],
	has_staged_updates: summary.has_staged_updates,
	item_kind: summary.item_kind,
	code_count: summary.code_count,
	freshness: mkFreshness(),
	...over,
});

const mountedUnmounts: (() => void)[] = [];

function Boom({ crash }: { crash: boolean }) {
	if (crash) throw new Error("Simulated render crash");
	return createElement("p", null, "Recovered cleanly");
}

function mount(node: React.ReactElement) {
	const container = win.document.createElement("div");
	win.document.body.appendChild(container);
	const root = createRoot(container as unknown as Element);
	flushSync(() => root.render(node));
	let active = true;
	const unmount = () => {
		if (!active) return;
		active = false;
		flushSync(() => root.unmount());
		container.remove();
	};
	mountedUnmounts.push(unmount);
	return {
		container,
		rerender: (next: React.ReactElement) => flushSync(() => root.render(next)),
		unmount,
	};
}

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
	el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
	val: string,
) => {
	const proto =
		el.tagName === "TEXTAREA"
			? win.HTMLTextAreaElement.prototype
			: el.tagName === "SELECT"
				? win.HTMLSelectElement.prototype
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
	while (mountedUnmounts.length > 0) {
		mountedUnmounts.pop()?.();
	}
	globalThis.fetch = origFetch;
	useProjectStore.getState().abortRunSse();
	useProjectStore.getState().applyDiscardReset();
	useProjectStore.setState({
		currentUrl: "/",
		activeProject: null,
		ontologyBundle: null,
		visibilityRefreshTick: 0,
		accountabilityDrawerOpen: false,
		dirtyFlags: createInitialDirtyFlags(),
		ontologyState: createInitialOntologyState(),
	});
	win.document.body.innerHTML = "";
});

describe("Stage 2 Explorer layer='all', ExtractedEvidenceTree, Inspector & Accountability Gate", () => {
	test("OntologyExplorerTab queries layer='all', renders all 6 status badges, and omits EvidencePreviewPane for structured-only concepts", async () => {
		const committedSum = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Account",
			concept_name: "Account",
			layer: "committed",
			has_staged_updates: false,
		});
		const stagedSum = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Settlement",
			concept_name: "Settlement",
			layer: "staged",
			grounding_source: "inferred",
			candidate_ids: ["cand-settle"],
		});
		const mixedSum = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Portfolio",
			concept_name: "Portfolio",
			layer: "committed",
			has_staged_updates: true,
			candidate_ids: ["cand-port-upd"],
		});

		const fetched: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			fetched.push(url);
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [committedSum, stagedSum, mixedSum],
						page: {
							limit: 50,
							offset: 0,
							total: 3,
							has_more: false,
							facets: { cluster: { Core: 3 } },
						},
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				const target = url.includes("Settlement")
					? stagedSum
					: url.includes("Portfolio")
						? mixedSum
						: committedSum;
				return new Response(JSON.stringify(mkDetail(target)));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		// Pre-populate queued accept, dismiss, and unsaved edit in ontologyState
		useProjectStore.setState({
			ontologyState: {
				...createInitialOntologyState(),
				committedProposalIds: ["cand-settle"],
				dismissedProposalIds: ["cand-port-upd"],
				pendingOps: [
					{
						op_type: "SetDescription",
						concept_uri: committedSum.concept_uri,
						description: "Edited account def",
						rationale: "Edit",
					},
				],
			},
		});

		const state = useProjectStore.getState().ontologyState;
		expect(
			deriveConceptStatusBadges(committedSum, state).map((b) => b.label),
		).toEqual(["Committed", "Unsaved Edit"]);
		expect(
			deriveConceptStatusBadges(stagedSum, state).map((b) => b.label),
		).toEqual(["Staged", "Queued Accept"]);
		expect(
			deriveConceptStatusBadges(mixedSum, state).map((b) => b.label),
		).toEqual(["Committed + Staged", "Queued Dismiss"]);

		let selectedUri: string | null = committedSum.concept_uri;
		const m = mount(
			createElement(OntologyExplorerTab, {
				projectId: "custody-w1",
				selectedUri,
				onSelectUri: (u: string | null) => {
					selectedUri = u;
				},
			}),
		);
		await flushUntil(
			() => m.container.textContent?.includes("Settlement") ?? false,
		);

		expect(fetched.some((u) => u.includes("layer=all"))).toBe(true);
		expect(m.container.textContent).toContain("Committed");
		expect(m.container.textContent).toContain("Staged");
		expect(m.container.textContent).toContain("Committed + Staged");
		expect(m.container.textContent).toContain("Queued Accept");
		expect(m.container.textContent).toContain("Queued Dismiss");
		expect(m.container.textContent).toContain("Unsaved Edit");

		// Structured-only Bindings & Citations omits EvidencePreviewPane and makes zero citation calls
		const bindingsTab = findBtn(m.container, "Bindings & Citations", true);
		flushSync(() => bindingsTab?.click());
		await flushUntil(
			() =>
				m.container.textContent?.includes(
					"No document citations (structured-only source).",
				) ?? false,
		);
		expect(m.container.textContent).toContain("positions.acct_id → account_id");
		expect(fetched.some((u) => u.includes("/ontology/citations/resolve"))).toBe(
			false,
		);
		expect(fetched.some((u) => u.includes("/evidence/documents/"))).toBe(false);
		m.unmount();
	});

	test("auto-prepend on staged-only concept/attribute description edits deduplicates by canonicalJson and ConceptAttributeInspector renders composite BK + attribute descriptions", () => {
		const stagedSummary = mkSummary({
			concept_uri: "urn:opendv:custody_ops:MarginCall",
			concept_name: "MarginCall",
			layer: "staged",
			bkcc: "PRIME_BROKER",
			candidate_ids: ["cand-mc"],
		});
		const stagedOp1 = {
			op_type: "AddConcept" as const,
			concept_uri: stagedSummary.concept_uri,
			concept_name: "MarginCall",
			description: "Initial staged margin call",
			key_authority_tier: "TIER_2_ENTERPRISE_SOR" as const,
			is_planned_deferral: false,
			rationale: "Staged extraction",
		};
		const stagedDetail = mkDetail(stagedSummary, {
			staged_ops: [stagedOp1 as unknown as Record<string, unknown>],
		});

		// canonicalJson sorts object keys deterministically
		expect(canonicalJson({ b: 2, a: { d: 4, c: 3 } })).toBe(
			canonicalJson({ a: { c: 3, d: 4 }, b: 2 }),
		);

		// Pre-seed equivalent stagedOp with reordered keys -> must deduplicate instead of duplicating
		const reorderedExisting = {
			rationale: "Staged extraction",
			is_planned_deferral: false,
			key_authority_tier: "TIER_2_ENTERPRISE_SOR",
			description: "Initial staged margin call",
			concept_name: "MarginCall",
			concept_uri: stagedSummary.concept_uri,
			op_type: "AddConcept",
		} as unknown as typeof stagedOp1;

		const next = buildNextStateWithDescriptionEdit(
			{
				...createInitialOntologyState(),
				pendingOps: [reorderedExisting],
				dismissedProposalIds: ["cand-mc"],
			},
			{
				detail: stagedDetail,
				autoPrependStaged: true,
				editOp: {
					op_type: "SetDescription",
					concept_uri: stagedSummary.concept_uri,
					description: "Steward refined margin call",
					rationale: "Steward edit",
				},
			},
		);
		expect(next.pendingOps.length).toBe(2);
		expect(next.pendingOps[1]?.op_type).toBe("SetDescription");
		expect(next.committedProposalIds).toEqual(["cand-mc"]);
		expect(next.dismissedProposalIds).toEqual([]);

		// ConceptAttributeInspector overview + edit mode
		useProjectStore.setState({
			ontologyState: {
				...createInitialOntologyState(),
				selectedConceptUri: stagedSummary.concept_uri,
				selectedAttributeName: "as_of_date",
			},
		});
		const m = mount(
			createElement(ConceptAttributeInspector, {
				detail: stagedDetail,
				mode: "overview",
			}),
		);
		expect(m.container.textContent).toContain("Ordered Composite PK (2 cols)");
		expect(m.container.textContent).toContain(
			"Collision Scope (BKCC): PRIME_BROKER",
		);
		expect(m.container.textContent).toContain("BK #1");
		expect(m.container.textContent).toContain("BK #2");
		expect(m.container.textContent).toContain("Reporting valuation date");

		// Switch to edit mode & queue attribute description edit -> auto-prepends AddConcept + appends UpdateAttributeMetadata
		m.rerender(
			createElement(ConceptAttributeInspector, {
				detail: stagedDetail,
				mode: "edit",
			}),
		);
		const textareas = Array.from(
			m.container.querySelectorAll("textarea"),
		) as unknown as HTMLTextAreaElement[];
		expect(textareas.length).toBe(2);
		flushSync(() =>
			setCtrlVal(
				textareas[1] as HTMLTextAreaElement,
				"NAV valuation cut-off date",
			),
		);
		const queueAttrBtn = findBtn(
			m.container,
			"Queue Attribute Description Edit",
		);
		flushSync(() => queueAttrBtn?.click());

		const ops = useProjectStore.getState().ontologyState.pendingOps;
		expect(ops.map((o) => o.op_type)).toEqual([
			"AddConcept",
			"UpdateAttributeMetadata",
		]);
		expect(
			useProjectStore.getState().ontologyState.committedProposalIds,
		).toEqual(["cand-mc"]);
		m.unmount();
	});

	test("ExtractedEvidenceTree syncs Concept->Attributes click inspection with Zustand, caches getOntologyConceptDetail, and omits EvidencePreviewPane when structured-only", async () => {
		const stagedSum = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Collateral",
			concept_name: "Collateral",
			layer: "staged",
			grounding_source: "glossary",
			confidence_tier: "HIGH_CONFIDENCE",
			candidate_ids: ["cand-collat"],
		});
		const stagedOp = {
			op_type: "AddConcept" as const,
			concept_uri: stagedSum.concept_uri,
			concept_name: "Collateral",
			description: "Pledged collateral",
			key_authority_tier: "TIER_2_ENTERPRISE_SOR" as const,
			rationale: "Staged",
		};
		const detail = mkDetail(stagedSum, {
			staged_ops: [stagedOp as unknown as Record<string, unknown>],
			document_citations: [],
		});

		let detailFetchCount = 0;
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [stagedSum],
						page: { limit: 50, offset: 0, total: 1, has_more: false },
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				detailFetchCount += 1;
				return new Response(JSON.stringify(detail));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const m = mount(
			createElement(ExtractedEvidenceTab, { projectId: "custody-w1" }),
		);
		await flushUntil(
			() => m.container.textContent?.includes("Collateral") ?? false,
		);
		await flushUntil(() => detailFetchCount === 1);

		// Expand concept -> lazy detail already cached, must NOT trigger extra fetch
		const expandBtn = m.container.querySelector(
			'button[aria-label="Expand Collateral"]',
		) as unknown as HTMLButtonElement;
		expect(expandBtn).toBeTruthy();
		flushSync(() => expandBtn.click());
		await flushUntil(
			() => m.container.textContent?.includes("as_of_date") ?? false,
		);
		expect(detailFetchCount).toBe(1);

		// Collapse & re-expand -> still cached (detailFetchCount remains 1)
		flushSync(() => expandBtn.click());
		flushSync(() => expandBtn.click());
		expect(detailFetchCount).toBe(1);

		// Click attribute inside expanded tree -> updates Zustand selectedAttributeName & inspector header
		const attrBtn = findBtn(m.container, "as_of_date");
		expect(attrBtn).toBeTruthy();
		flushSync(() => attrBtn?.click());
		expect(useProjectStore.getState().ontologyState.selectedConceptUri).toBe(
			stagedSum.concept_uri,
		);
		expect(useProjectStore.getState().ontologyState.selectedAttributeName).toBe(
			"as_of_date",
		);
		expect(m.container.textContent).toContain("Collateral · as_of_date");
		expect(m.container.textContent).toContain("positions.val_dt → as_of_date");
		expect(m.container.textContent).not.toContain("Verbatim Quoted Passages");

		// Queue Steward-Edited Description for the selected attribute
		const descTa = m.container.querySelector(
			"textarea",
		) as unknown as HTMLTextAreaElement;
		flushSync(() => setCtrlVal(descTa, "Collateral mark-to-market date"));
		flushSync(() =>
			findBtn(m.container, "Queue Attribute Description Edit")?.click(),
		);
		expect(
			useProjectStore
				.getState()
				.ontologyState.pendingOps.some(
					(o) =>
						o.op_type === "UpdateAttributeMetadata" &&
						o.attribute_name === "as_of_date" &&
						o.description === "Collateral mark-to-market date",
				),
		).toBe(true);

		// Dismiss then Accept syncs Zustand dismissedProposalIds / committedProposalIds
		const dismissBtn = findBtn(m.container, "Dismiss", true);
		flushSync(() => dismissBtn?.click());
		await flushUntil(() =>
			useProjectStore
				.getState()
				.ontologyState.dismissedProposalIds.includes("cand-collat"),
		);
		expect(m.container.textContent).toContain("Queued Dismiss");

		const acceptBtn = findBtn(m.container, "Accept", true);
		flushSync(() => acceptBtn?.click());
		await flushUntil(() =>
			useProjectStore
				.getState()
				.ontologyState.committedProposalIds.includes("cand-collat"),
		);
		expect(
			useProjectStore
				.getState()
				.ontologyState.dismissedProposalIds.includes("cand-collat"),
		).toBe(false);
		expect(m.container.textContent).toContain("Queued Accept");

		// visibilityRefreshTick invalidates lazy detail cache
		flushSync(() => useProjectStore.getState().bumpVisibilityRefresh());
		await flushUntil(() => detailFetchCount === 2);
		m.unmount();
	});

	test("ColumnAccountabilityPanel pre-selects suggestions without mutating confirmedExclusions until Confirm Selected Exclusions (N) is clicked, and BusinessConceptsPage falls back to base_revision_id='genesis'", async () => {
		const accResp: ColumnAccountabilityResp = {
			total_columns: 4,
			mapped_count: 1,
			confirmed_exclusion_count: 0,
			staged_unaccepted_count: 0,
			needs_confirmation_count: 0,
			suggested_exclusion_count: 2,
			unmapped_count: 1,
			commit_allowed: false,
			entries: [
				{
					source_id: "src-1",
					table_id: "positions",
					col_name: "acct_id",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: false,
					is_pii: false,
					state: "MAPPED",
					mapped_concept_uris: ["urn:opendv:custody_ops:Account"],
				},
				{
					source_id: "src-1",
					table_id: "positions",
					col_name: "etl_batch_id",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: true,
					is_pii: false,
					state: "SUGGESTED_EXCLUSION",
					suggested_category: "system_audit_metadata",
					suggested_rationale:
						"ETL ingestion batch identifier excluded from business ontology.",
				},
				{
					source_id: "src-1",
					table_id: "positions",
					col_name: "row_surrogate_sk",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: true,
					is_pii: false,
					state: "SUGGESTED_EXCLUSION",
					suggested_category: "technical_surrogate",
					suggested_rationale: "Database synthetic surrogate sequence key.",
				},
				{
					source_id: "src-1",
					table_id: "positions",
					col_name: "custody_flag",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: true,
					is_pii: false,
					state: "UNMAPPED",
				},
			],
			freshness: mkFreshness(),
		};

		const capturedValidateBodies: Record<string, unknown>[] = [];
		const capturedCommitBodies: Record<string, unknown>[] = [];

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/ontology/accountability")) {
				if (init?.method === "POST") {
					const body = JSON.parse(String(init.body ?? "{}")) as {
						operations?: {
							op_type?: string;
							binding?: { table_id: string; col_name: string };
						}[];
						confirmed_exclusions?: {
							source_id: string;
							table_id: string;
							col_name: string;
							category: string;
							rationale: string;
						}[];
					};
					const boundCols = new Set(
						(body.operations ?? [])
							.filter((op) => op.op_type === "AddTableBinding" && op.binding)
							.map((op) => `${op.binding?.table_id}::${op.binding?.col_name}`),
					);
					const exclMap = new Map(
						(body.confirmed_exclusions ?? []).map((ex) => [
							`${ex.table_id}::${ex.col_name}`,
							ex,
						]),
					);
					let mapped = 0;
					let conf = 0;
					let sug = 0;
					let unmap = 0;
					const nextEntries = (accResp.entries ?? []).map((entry) => {
						const pk = `${entry.table_id}::${entry.col_name}`;
						const ex = exclMap.get(pk);
						if (ex) {
							conf += 1;
							return {
								...entry,
								state: "CONFIRMED_EXCLUSION" as const,
								exclusion: {
									...ex,
									confirmed_by: "human" as const,
								},
							};
						}
						if (boundCols.has(pk) || entry.state === "MAPPED") {
							mapped += 1;
							return { ...entry, state: "MAPPED" as const };
						}
						if (entry.state === "SUGGESTED_EXCLUSION") {
							sug += 1;
							return entry;
						}
						unmap += 1;
						return { ...entry, state: "UNMAPPED" as const };
					});
					return new Response(
						JSON.stringify({
							...accResp,
							entries: nextEntries,
							mapped_count: mapped,
							confirmed_exclusion_count: conf,
							suggested_exclusion_count: sug,
							unmapped_count: unmap,
							commit_allowed: sug === 0 && unmap === 0,
						}),
					);
				}
				return new Response(JSON.stringify(accResp));
			}
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [],
						page: { limit: 50, offset: 0, total: 0, has_more: false },
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.endsWith("/ontology/validate") && init?.method === "POST") {
				capturedValidateBodies.push(
					JSON.parse(String(init.body)) as Record<string, unknown>,
				);
				return new Response(
					JSON.stringify({ valid: true, diagnostics: [], proposed_bump: null }),
				);
			}
			if (url.endsWith("/ontology/commit") && init?.method === "POST") {
				capturedCommitBodies.push(
					JSON.parse(String(init.body)) as Record<string, unknown>,
				);
				return new Response(
					JSON.stringify({
						revision_id: "ont-0.1.0-genesis",
						ontology_version: "0.1.0",
						committed_at: "2026-12-01T00:10:00Z",
						rationale: "Committed",
					}),
				);
			}
			if (url.endsWith("/projects/custody-w1")) {
				return new Response(
					JSON.stringify(
						mkProject({ active_ontology_rev_id: "ont-0.1.0-genesis" }),
					),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/custody-w1/concepts?tab=explorer",
			activeProject: mkProject({ active_ontology_rev_id: null }),
			accountabilityDrawerOpen: true,
			ontologyState: {
				...createInitialOntologyState(),
				base_revision_id: null,
				pendingOps: [
					{
						op_type: "AddTableBinding",
						concept_uri: "urn:opendv:custody_ops:Account",
						binding: {
							source_id: "src-1",
							table_id: "positions",
							col_name: "custody_flag",
							attribute_name: "custody_flag",
						},
						rationale: "Map remaining column",
					},
				],
			},
		});

		expect(
			countUnsavedOntologyEdits({
				...createInitialOntologyState(),
				pendingOps: [
					{
						op_type: "AddConcept",
						concept_uri: "urn:opendv:custody_ops:Settlement",
						concept_name: "Settlement",
						description: "Trade settlement",
						key_authority_tier: "TIER_2_ENTERPRISE_SOR",
						is_planned_deferral: false,
						rationale: "Staged extraction",
					},
				],
				committedProposalIds: ["cand-settle"],
			}),
		).toBe(1);
		expect(
			countUnsavedOntologyEdits({
				...createInitialOntologyState(),
				committedProposalIds: ["cand-op-less"],
			}),
		).toBe(1);
		expect(
			countUnsavedOntologyEdits({
				...createInitialOntologyState(),
				dismissedProposalIds: ["cand-settle"],
			}),
		).toBe(1);

		const m = mount(createElement(BusinessConceptsPage));
		await flushUntil(
			() =>
				m.container.textContent?.includes("Suggested System Exclusion (2)") ??
				false,
		);
		expect(m.container.textContent).toContain("1 unsaved edit(s)");

		// All 2 suggested exclusions pre-selected, yet confirmedExclusions must STILL be empty
		const checkboxes = Array.from(
			m.container.querySelectorAll('dialog input[type="checkbox"]'),
		) as unknown as HTMLInputElement[];
		expect(checkboxes.length).toBe(2);
		expect(checkboxes.every((c) => c.checked)).toBe(true);
		expect(
			useProjectStore.getState().ontologyState.confirmedExclusions.length,
		).toBe(0);
		expect(m.container.textContent).toContain(
			"Confirm Selected Exclusions (2)",
		);
		// Server preview maps custody_flag via pendingOps AddTableBinding -> Zero unmapped!
		expect(m.container.textContent).toContain("Unmapped: 0");

		// Uncheck second suggestion -> button updates to (1)
		flushSync(() => checkboxes[1]?.click());
		expect(m.container.textContent).toContain(
			"Confirm Selected Exclusions (1)",
		);

		// Confirm Selected Exclusions (1) -> promotes only etl_batch_id into confirmedExclusions
		const confirmBtn = findBtn(m.container, "Confirm Selected Exclusions (1)");
		flushSync(() => confirmBtn?.click());
		await flushUntil(
			() => m.container.textContent?.includes("Steward Excluded (1)") ?? false,
		);
		const confirmed =
			useProjectStore.getState().ontologyState.confirmedExclusions;
		expect(confirmed.length).toBe(1);
		expect(confirmed[0]?.col_name).toBe("etl_batch_id");
		expect(m.container.textContent).toContain("Steward Excluded (1)");

		// Undo removes it back; re-confirm all 2
		flushSync(() => findBtn(m.container, "Undo", true)?.click());
		await flushUntil(
			() =>
				(useProjectStore.getState().ontologyState.confirmedExclusions.length ===
					0 &&
					m.container.textContent?.includes(
						"Suggested System Exclusion (2)",
					)) ??
				false,
		);

		const checkboxesAfterUndo = Array.from(
			m.container.querySelectorAll('dialog input[type="checkbox"]'),
		) as unknown as HTMLInputElement[];
		flushSync(() => checkboxesAfterUndo[1]?.click());
		flushSync(() =>
			findBtn(m.container, "Confirm Selected Exclusions (2)")?.click(),
		);
		await flushUntil(
			() =>
				m.container.textContent?.includes("Ready to validate and save.") ??
				false,
		);
		expect(
			useProjectStore.getState().ontologyState.confirmedExclusions.length,
		).toBe(2);
		expect(m.container.textContent).toContain("Ready to validate and save.");

		// Close drawer & click Validate & Save -> Genesis v0.0.0 sends base_revision_id="genesis"
		flushSync(() => findBtn(m.container, "Close", true)?.click());
		const saveBtn = findBtn(m.container, "Validate & Save");
		expect(saveBtn).toBeTruthy();
		flushSync(() => saveBtn?.click());
		await flushUntil(() => capturedCommitBodies.length === 1);

		expect(capturedValidateBodies[0]?.base_revision_id).toBe("genesis");
		expect(capturedCommitBodies[0]?.base_revision_id).toBe("genesis");
		expect(
			(capturedCommitBodies[0]?.confirmed_exclusions as unknown[] | undefined)
				?.length,
		).toBe(2);
		m.unmount();
		expect(typeof ColumnAccountabilityPanel).toBe("function");
	});

	test("Regression: structured DecimalType/ArrayType/MapType logical_type objects render cleanly in Explorer, Edit & ExtractedEvidenceTree, and ViewErrorBoundary isolates render faults", async () => {
		expect(formatLogicalType("INT32")).toBe("INT32");
		expect(
			formatLogicalType({ kind: "DECIMAL", precision: 38, scale: 10 }),
		).toBe("DECIMAL(38,10)");
		expect(
			formatLogicalType({ kind: "ARRAY", element_type: "UTF8_STRING" }),
		).toBe("ARRAY<UTF8_STRING>");
		expect(
			formatLogicalType({
				kind: "MAP",
				key_type: "UTF8_STRING",
				value_type: { kind: "DECIMAL", precision: 18, scale: 4 },
			}),
		).toBe("MAP<UTF8_STRING, DECIMAL(18,4)>");
		expect(formatLogicalType(null)).toBe("UTF8_STRING");

		const holdingSum = mkSummary({
			concept_uri: "urn:opendv:asset_management:13fholding",
			concept_name: "13fHolding",
			layer: "staged",
			grounding_source: "glossary",
			has_staged_updates: true,
			attr_count: 3,
			candidate_ids: ["cand-13f"],
		});
		const holdingDetail = mkDetail(holdingSum, {
			attributes: [
				{
					name: "holding_id",
					logical_type: "UTF8_STRING",
					is_business_key: true,
					is_pii: false,
					nullable: false,
					description: null,
					origin: "staged",
				},
				{
					name: "market_value_usd",
					// Real API payload shape seen in uat-real-am when UpdateAttributeMetadata carries DecimalType
					logical_type: {
						kind: "DECIMAL",
						precision: 38,
						scale: 10,
					} as unknown as string,
					is_business_key: false,
					is_pii: false,
					nullable: false,
					description: null,
					origin: "staged",
				},
				{
					name: "tag_weights",
					logical_type: {
						kind: "MAP",
						key_type: "UTF8_STRING",
						value_type: { kind: "DECIMAL", precision: 10, scale: 2 },
					} as unknown as string,
					is_business_key: false,
					is_pii: false,
					nullable: true,
					description: null,
					origin: "staged",
				},
			],
		});

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [holdingSum],
						page: {
							limit: 50,
							offset: 0,
							total: 1,
							has_more: false,
							facets: { cluster: { "Holdings 13F": 1 } },
						},
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				return new Response(JSON.stringify(holdingDetail));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		let selected: string | null = null;
		const expM = mount(
			createElement(OntologyExplorerTab, {
				projectId: "uat-real-am",
				selectedUri: selected,
				onSelectUri: (u: string | null) => {
					selected = u;
				},
			}),
		);
		await flushUntil(
			() => expM.container.textContent?.includes("market_value_usd") ?? false,
		);
		expect(expM.container.textContent).toContain("DECIMAL(38,10)");
		expect(expM.container.textContent).toContain(
			"MAP<UTF8_STRING, DECIMAL(10,2)>",
		);

		// Edit tab option label must also format structured logical_type without throwing
		flushSync(() => findBtn(expM.container, "Edit", true)?.click());
		expect(expM.container.textContent).toContain(
			"market_value_usd (DECIMAL(38,10))",
		);
		expM.unmount();

		// ExtractedEvidenceTree expanded concept must also render structured logical_type safely
		const evM = mount(
			createElement(ExtractedEvidenceTab, { projectId: "uat-real-am" }),
		);
		await flushUntil(
			() => evM.container.textContent?.includes("13fHolding") ?? false,
		);
		const expandBtn = evM.container.querySelector(
			'button[aria-label="Expand 13fHolding"]',
		) as unknown as HTMLButtonElement;
		expect(expandBtn).toBeTruthy();
		flushSync(() => expandBtn.click());
		await flushUntil(
			() => evM.container.textContent?.includes("DECIMAL(38,10)") ?? false,
		);
		expect(evM.container.textContent).toContain("DECIMAL(38,10)");
		evM.unmount();

		// ViewErrorBoundary catches render exceptions without unmounting outer <main> and resets on navigation
		const origErr = console.error;
		console.error = () => undefined;
		try {
			const ebM = mount(
				createElement(
					"main",
					null,
					createElement(
						ViewErrorBoundary,
						{ resetKey: "/projects/p1/concepts?tab=explorer" },
						createElement(Boom, { crash: true }),
					),
				),
			);
			expect(ebM.container.querySelector("main")).toBeTruthy();
			expect(ebM.container.textContent).toContain("Simulated render crash");
			ebM.rerender(
				createElement(
					"main",
					null,
					createElement(
						ViewErrorBoundary,
						{ resetKey: "/projects/p1/concepts?tab=evidence" },
						createElement(Boom, { crash: false }),
					),
				),
			);
			expect(ebM.container.textContent).toContain("Recovered cleanly");
			ebM.unmount();
		} finally {
			console.error = origErr;
		}
	});

	test("formatOpSummary/Tooltip, describeGroundingPath, and individual Concept Attributes + Connected Concepts render across Explorer & Extracted Evidence", async () => {
		expect(
			formatOpSummary({
				op_type: "AddRelationship",
				relationship: {
					relationship_uri: "urn:rel:filed_by",
					relationship_name: "FILED_BY",
					source_concept_uri: "urn:opendv:am:13fholding",
					target_concept_uri: "urn:opendv:am:filer",
					cardinality: "MANY_TO_ONE",
					target_link: "lnk_holding_filer",
				},
			}),
		).toBe("AddRelationship: 13fholding —[FILED_BY (N:1)]→ filer");

		const kaOp = {
			op_type: "SetConceptKeyAuthority",
			concept_uri: "urn:opendv:am:security",
			key_authority_tier: "TIER_1_GLOBAL_STD",
			bkcc_default: "CUSIP",
			rationale: "Global security ticker/CUSIP standard.",
		};
		expect(formatOpSummary(kaOp)).toBe(
			"SetConceptKeyAuthority: Global Standard Key · BKCC: CUSIP",
		);
		expect(formatOpTooltip(kaOp)).toContain("Tier Code: TIER_1_GLOBAL_STD");
		expect(formatOpTooltip(kaOp)).toContain(
			"Rationale: Global security ticker/CUSIP standard.",
		);

		expect(
			formatOpSummary({
				op_type: "AddKeyAuthorityPattern",
				concept_uri: "urn:opendv:am:security",
				pattern: {
					tier: "TIER_2_ENTERPRISE_SOR",
					authority_name: "SEC_CIK",
					column_patterns: ["filer_cik", "cik"],
					bkcc_policy: "fixed_scope",
				},
			}),
		).toBe(
			"AddKeyAuthorityPattern: SEC_CIK [filer_cik, cik] (Enterprise System-of-Record Key)",
		);
		expect(
			formatOpSummary({
				op_type: "AddEnumeration",
				enumeration: {
					enum_uri: "urn:enum:discretion",
					enumeration_name: "DiscretionType",
					target_reference_table: "ref_discretion",
					codes: { SOLE: "Sole", SHARED: "Shared" },
				},
			}),
		).toBe("AddEnumeration: DiscretionType → ref_discretion (2 codes)");
		expect(
			formatOpSummary({
				op_type: "AddExternalMapping",
				concept_uri: "urn:opendv:am:security",
				mapping: {
					standard_uri: "https://spec.edmcouncil.org/fibo/Security",
					mapping_type: "skos:exactMatch",
					confidence: "0.95",
				},
			}),
		).toBe("AddExternalMapping: Security (skos:exactMatch, 0.95)");
		expect(
			formatOpSummary({
				op_type: "UpdateAttributeMetadata",
				concept_uri: "urn:opendv:am:security",
				attribute_name: "cusip",
				is_business_key: false,
				description: "9-char CUSIP",
			}),
		).toContain("UpdateAttributeMetadata: cusip (BK=false");
		expect(
			formatOpSummary({
				op_type: "SetDescription",
				concept_uri: "urn:opendv:am:security",
				description: "Exchange-traded security",
			}),
		).toBe('SetDescription: "Exchange-traded security"');
		expect(
			formatOpSummary({
				op_type: "AddTableBinding",
				concept_uri: "urn:opendv:am:security",
				binding: {
					source_id: "src-1",
					table_id: "securities",
					col_name: "ticker",
					attribute_name: "ticker",
				},
			}),
		).toBe("AddTableBinding: securities.ticker → ticker");
		expect(
			formatOpSummary({
				op_type: "AddAttribute",
				concept_uri: "urn:opendv:am:security",
				attribute: {
					name: "ticker",
					logical_type: "UTF8_STRING",
					is_business_key: true,
					is_pii: false,
				},
			}),
		).toBe("AddAttribute: ticker (UTF8_STRING, BK)");
		expect(
			formatOpSummary({
				op_type: "AddConcept",
				concept_uri: "urn:opendv:am:security",
				concept_name: "Security",
				key_authority_tier: "TIER_1_GLOBAL_STD",
			}),
		).toBe("AddConcept: Security (Global Standard Key)");
		expect(
			formatOpSummary({
				op_type: "CustomFutureOp",
				scope_flag: "strict",
			}),
		).toBe("CustomFutureOp: scope_flag=strict");

		expect(describeGroundingPath("PATH_A1")).toMatchObject({
			label: "Direct Standard Match",
			tone: "ok",
		});
		expect(describeGroundingPath("PATH_A2")).toMatchObject({
			label: "Close Standard Match (Review)",
			tone: "sal",
		});
		expect(describeGroundingPath("PATH_B1")).toMatchObject({
			label: "Empirical Source Concept",
			tone: "warn",
		});
		expect(describeGroundingPath("PATH_B2")).toMatchObject({
			label: "Low-Confidence Inference (Quarantined)",
			tone: "err",
		});
		expect(describeGroundingPath(null)).toMatchObject({
			label: "Unclassified Grounding",
			tone: "warn",
		});

		const holdingUri = "urn:opendv:am:13fholding";
		const filerUri = "urn:opendv:am:filer";
		const holdingSummary = mkSummary({
			concept_uri: holdingUri,
			concept_name: "13fHolding",
			layer: "staged",
			has_staged_updates: true,
			attr_count: 1,
			rel_count: 1,
			binding_count: 1,
			candidate_ids: ["cand-h"],
		});
		const filerSummary = mkSummary({
			concept_uri: filerUri,
			concept_name: "InstitutionalFiler",
			layer: "staged",
			has_staged_updates: true,
			attr_count: 1,
			rel_count: 1,
			binding_count: 1,
			candidate_ids: ["cand-f"],
		});
		const sharedRels = [
			{
				relationship_uri: "urn:rel:filed_by",
				relationship_name: "FILED_BY",
				source_concept_uri: holdingUri,
				target_concept_uri: filerUri,
				cardinality: "MANY_TO_ONE",
				target_link: "lnk_holding_filer",
				direction: "outgoing" as const,
			},
		];
		const holdingDetail: OntologyConceptDetailResp = {
			freshness: mkFreshness(),
			summary: holdingSummary,
			item_kind: "concept",
			code_count: 0,
			description: "Reported 13F holding",
			synonyms: [],
			attributes: [
				{
					name: "holding_id",
					logical_type: "UTF8_STRING",
					sql_type_hint: "TEXT",
					nullable: false,
					is_business_key: true,
					is_pii: false,
					description: "Primary holding identifier",
					origin: "staged",
				},
			],
			relationships: sharedRels,
			table_bindings: [
				{
					source_id: "src-1",
					table_id: "holdings_13f",
					col_name: "holding_id",
					attribute_name: "holding_id",
					match_confidence: "exact_column",
				},
			],
			document_citations: [],
			neighbor_uris: [filerUri],
			scoped_yaml: "concept:\n  concept_name: 13fHolding\n",
			has_staged_updates: true,
			candidate_ids: ["cand-h"],
			staged_ops: [
				{
					op_type: "AddRelationship",
					relationship: {
						relationship_uri: "urn:rel:filed_by",
						relationship_name: "FILED_BY",
						source_concept_uri: holdingUri,
						target_concept_uri: filerUri,
						cardinality: "MANY_TO_ONE",
						target_link: "lnk_holding_filer",
					},
				},
				kaOp,
			],
			grounding_path: "PATH_B1",
			bm25_score: 0.84,
			external_mappings: [],
			mcp_evidence: [],
		};

		// ConceptAttributeInspector Overview renders attributes + clickable connected concepts
		const jumpedUris: string[] = [];
		const caiM = mount(
			createElement(ConceptAttributeInspector, {
				detail: holdingDetail,
				mode: "overview",
				conceptNameMap: { [filerUri]: "InstitutionalFiler" },
				onSelectConcept: (uri: string) => {
					jumpedUris.push(uri);
				},
			}),
		);
		expect(caiM.container.textContent).toContain("Connected Concepts (1)");
		expect(caiM.container.textContent).toContain("FILED_BY");
		expect(caiM.container.textContent).toContain("N:1");
		const connBtn = findBtn(caiM.container, "InstitutionalFiler", true);
		expect(connBtn).toBeTruthy();
		flushSync(() => connBtn?.click());
		expect(jumpedUris).toEqual([filerUri]);
		caiM.unmount();

		// ExtractedEvidenceTab renders parameterized op pills + tooltips, plain grounding tag, attributes, and connected concepts
		useProjectStore.setState({
			activeProject: mkProject({ project_id: "p-ev-detail" }),
			ontologyState: createInitialOntologyState(),
			ontologyBundle: null,
			dirtyFlags: createInitialDirtyFlags(),
			lastProblem: null,
		});
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = typeof input === "string" ? input : input.toString();
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [holdingSummary, filerSummary],
						page: {
							limit: 50,
							offset: 0,
							total: 2,
							has_more: false,
							facets: {},
						},
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				return new Response(JSON.stringify(holdingDetail));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const evTabM = mount(
			createElement(ExtractedEvidenceTab, { projectId: "p-ev-detail" }),
		);
		await flushUntil(
			() =>
				evTabM.container.textContent?.includes("Empirical Source Concept") ??
				false,
		);
		expect(evTabM.container.textContent).toContain(
			"AddRelationship: 13fholding —[FILED_BY (N:1)]→ filer",
		);
		expect(evTabM.container.textContent).toContain(
			"SetConceptKeyAuthority: Global Standard Key · BKCC: CUSIP",
		);
		expect(evTabM.container.textContent).toContain("Attributes (1)");
		expect(evTabM.container.textContent).toContain("Connected Concepts (1)");
		const kaPill = Array.from(evTabM.container.querySelectorAll("span")).find(
			(s) =>
				s.textContent?.includes("SetConceptKeyAuthority: Global Standard Key"),
		);
		expect(kaPill?.getAttribute("title")).toContain("TIER_1_GLOBAL_STD");
		const gpPill = Array.from(evTabM.container.querySelectorAll("span")).find(
			(s) => s.textContent === "Empirical Source Concept",
		);
		expect(gpPill?.getAttribute("title")).toContain("PATH_B1");
		evTabM.unmount();
	});

	test("Focused Concept Graph lives inside OntologyExplorerTab Concept Inspector and BusinessConceptsPage routes ?tab=graph directly to it", async () => {
		const holdingUri = "urn:opendv:custody_ops:13fHolding";
		const filerUri = "urn:opendv:custody_ops:InstitutionalFiler";
		const holdingSummary = mkSummary({
			concept_uri: holdingUri,
			concept_name: "13fHolding",
			layer: "committed",
		});
		const filerSummary = mkSummary({
			concept_uri: filerUri,
			concept_name: "InstitutionalFiler",
			layer: "committed",
		});
		const extraNeighbors = Array.from(
			{ length: 40 },
			(_, idx) => `urn:opendv:custody_ops:Neighbor${idx + 1}`,
		);
		const holdingDetail: OntologyConceptDetailResp = {
			...mkDetail(holdingSummary, {
				neighbor_uris: [filerUri, ...extraNeighbors],
				table_bindings: [
					{
						source_id: "src-1",
						table_id: "holdings_tbl",
						col_name: "cik",
						attribute_name: "cik",
						match_confidence: "exact_column",
					},
					{
						source_id: "src-1",
						table_id: "holdings_tbl",
						col_name: "cusip",
						attribute_name: "cusip",
						match_confidence: "exact_column",
					},
				],
			}),
			relationships: [
				{
					relationship_uri: "urn:rel:filed_by",
					relationship_name: "FILED_BY",
					source_concept_uri: holdingUri,
					target_concept_uri: filerUri,
					cardinality: "MANY_TO_ONE",
					target_link: "lnk_holding_filer",
					direction: "outgoing",
				},
			],
		};

		const slice = buildFocusedConceptGraphSlice(holdingDetail, {
			[filerUri]: "InstitutionalFiler",
		});
		expect(slice.nodes.length).toBeLessThanOrEqual(60);
		expect(slice.nodes.some((n) => n.id === holdingUri)).toBe(true);
		expect(slice.nodes.some((n) => n.id === "tbl:holdings_tbl")).toBe(true);
		expect(
			slice.edges.some(
				(e) =>
					e.source === holdingUri &&
					e.target === filerUri &&
					e.label === "FILED_BY",
			),
		).toBe(true);
		expect(
			slice.edges.some(
				(e) =>
					e.source === "tbl:holdings_tbl" &&
					e.target === holdingUri &&
					e.label === "cik (+1 col)",
			),
		).toBe(true);

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = typeof input === "string" ? input : input.toString();
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [holdingSummary, filerSummary],
						page: {
							limit: 50,
							offset: 0,
							total: 2,
							has_more: false,
							facets: {},
						},
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				return new Response(JSON.stringify(holdingDetail));
			}
			if (url.includes("/ontology/glossary")) {
				return new Response(
					JSON.stringify({
						status: "ACTIVE",
						revision_etag: "etag-1",
						terms: [],
						approved_count: 0,
						draft_count: 0,
					}),
				);
			}
			if (url.includes("/runs")) return new Response("[]");
			return new Response("{}");
		}) as unknown as typeof fetch;

		// 1. OntologyExplorerTab includes Focused Concept Graph in Concept Inspector and opens graph canvas on click
		let selected: string | null = holdingUri;
		const expM = mount(
			createElement(OntologyExplorerTab, {
				projectId: "p-graph-tab",
				selectedUri: selected,
				onSelectUri: (u: string | null) => {
					selected = u;
				},
			}),
		);
		await flushUntil(
			() =>
				expM.container.textContent?.includes("Concept Inspector") ||
				Boolean(findBtn(expM.container, "Focused Concept Graph", true)),
		);
		const inspectorTablist = expM.container.querySelector(
			'[role="tablist"][aria-label="Concept Inspector"]',
		);
		expect(inspectorTablist).toBeTruthy();
		const graphInspectorTab = findBtn(
			expM.container,
			"Focused Concept Graph",
			true,
		);
		expect(graphInspectorTab).toBeTruthy();
		flushSync(() => graphInspectorTab?.click());
		try {
			await flushUntil(
				() =>
					expM.container.textContent?.includes(
						"Connected Concepts & Source Tables",
					) ?? false,
			);
			expect(
				expM.container.querySelector(
					'[aria-label="Focused Concept 1-Hop Neighborhood"]',
				),
			).toBeTruthy();
			// FocusedConceptGraphPanel hides MiniMap to prevent node occlusion on narrow panes
			expect(expM.container.querySelector(".react-flow__minimap")).toBeNull();
			// Non-clickable bronze source-table nodes keep cursor: default
			const bronzeEl = Array.from(expM.container.querySelectorAll("div")).find(
				(el) => el.textContent?.includes("holdings_tbl") && el.style.cursor,
			);
			expect(bronzeEl?.style.cursor).toBe("default");
			expect(expM.container.textContent).toContain("Showing first 60 nodes");
		} finally {
			expM.unmount();
		}

		// 1b. BipartiteGraphCanvas retains MiniMap by default (Stage 3 VaultZoneExplorerTab) and FocusedConceptGraphPanel shows truncation only when > 60 nodes
		const defaultCanvas = mount(
			createElement(BipartiteGraphCanvas, {
				nodes: slice.nodes,
				edges: slice.edges,
			}),
		);
		expect(
			defaultCanvas.container.querySelector(".react-flow__minimap"),
		).toBeTruthy();
		defaultCanvas.unmount();

		expect(slice.truncated).toBe(true);
		const smallSlice = buildFocusedConceptGraphSlice({
			...holdingDetail,
			neighbor_uris: [filerUri],
			relationships: [],
		});
		expect(smallSlice.truncated).toBe(false);
		expect(formatKeyTierLabel("TIER_1_GLOBAL_STANDARD")).toBe(
			"Global Standard Key",
		);
		expect(formatKeyTierLabel("TIER_1_GLOBAL_STD")).toBe("Global Standard Key");
		expect(formatKeyTierLabel("TIER_3_LOCAL_SCOPED")).toBe("Local Scoped Key");

		const manyTables = Array.from({ length: 30 }, (_, i) => ({
			source_id: "src1",
			table_id: `src1:t${i}`,
			col_name: "id",
			attribute_name: "id",
			match_confidence: "exact_column" as const,
		}));
		const truncatedSlice = buildFocusedConceptGraphSlice({
			...holdingDetail,
			summary: { ...holdingSummary, key_tier: "TIER_3_LOCAL_SCOPED" },
			table_bindings: manyTables,
		});
		expect(truncatedSlice.truncated).toBe(true);
		expect(truncatedSlice.nodes[0]?.data.badge).toBe("Local Scoped Key");

		// 2. BusinessConceptsPage has 3 top-level Stage 2 Views and ?tab=graph opens Explorer + Focused Concept Graph
		useProjectStore.setState({
			activeProject: mkProject({ project_id: "p-graph-tab" }),
			currentUrl: "/projects/p-graph-tab/concepts?tab=graph",
			ontologyState: createInitialOntologyState(),
			glossaryState: null,
			activeStep4Run: null,
			dirtyFlags: createInitialDirtyFlags(),
			lastProblem: null,
		});
		const pageM = mount(createElement(BusinessConceptsPage));
		await flushUntil(
			() =>
				pageM.container.textContent?.includes(
					"Connected Concepts & Source Tables",
				) ?? false,
		);
		const topTabs = Array.from(
			pageM.container.querySelectorAll(
				'[role="tablist"][aria-label="Stage 2 Views"] > button[role="tab"]',
			),
		).map((b) => b.textContent?.trim() ?? "");
		expect(topTabs).toEqual([
			"Ontology Explorer",
			"Extracted Evidence",
			"Draft Glossary & Holds",
		]);
		const activeInspectorGraph = pageM.container.querySelector(
			'[role="tablist"][aria-label="Concept Inspector"] button[role="tab"][aria-selected="true"]',
		);
		expect(activeInspectorGraph?.textContent?.trim()).toBe(
			"Focused Concept Graph",
		);
		expect(
			pageM.container.querySelector(
				'[aria-label="Focused Concept 1-Hop Neighborhood"]',
			),
		).toBeTruthy();
		pageM.unmount();
	});

	test("Phase 5: topological sort, Accept All Ready + enums, Explorer enum read-only guard, mixed tentative confirm/dismiss/undo", async () => {
		const sorted = sortOntologyDeltasTopologically([
			{
				op_type: "AddRelationship",
				relationship: {
					relationship_uri: "urn:r:1",
					relationship_name: "HAS_CCY",
					source_concept_uri: "urn:c:Trade",
					target_concept_uri: "urn:c:Ccy",
					cardinality: "MANY_TO_ONE",
					target_link: "lnk_t_c",
					grain_semantics: "Per trade",
					description: "Ccy",
					is_planned_deferral: false,
				},
				rationale: "rel",
			},
			{
				op_type: "UpdateAttributeMetadata",
				concept_uri: "urn:c:Trade",
				attribute_name: "ccy",
				nullable: false,
				rationale: "meta",
			},
			{
				op_type: "AddTableBinding",
				concept_uri: "urn:c:Trade",
				binding: {
					source_id: "s1",
					table_id: "s1:trades",
					col_name: "ccy",
					attribute_name: "ccy",
				},
				rationale: "bind",
			},
			{
				op_type: "AddAttribute",
				concept_uri: "urn:c:Trade",
				attribute: {
					name: "ccy",
					logical_type: "UTF8_STRING",
					sql_type_hint: "VARCHAR",
					nullable: true,
					is_business_key: false,
					is_pii: false,
				},
				rationale: "attr",
			},
			{
				op_type: "AddEnumerationCode",
				enum_uri: "urn:e:Ccy",
				code: "USD",
				description: "US Dollar",
				rationale: "code",
			},
			{
				op_type: "AddEnumeration",
				enumeration: {
					enum_uri: "urn:e:Ccy",
					enumeration_name: "Currency",
					target_reference_table: "ref_ccy",
					codes: { EUR: "Euro" },
					description: "Currency codes",
				},
				rationale: "enum",
			},
			{
				op_type: "AddConcept",
				concept_uri: "urn:c:Trade",
				concept_name: "Trade",
				description: "Trade",
				key_authority_tier: "TIER_2_ENTERPRISE_SOR",
				is_planned_deferral: false,
				rationale: "concept",
			},
		]);
		expect(sorted.map((o) => o.op_type)).toEqual([
			"AddConcept",
			"AddEnumeration",
			"AddEnumerationCode",
			"AddAttribute",
			"AddTableBinding",
			"UpdateAttributeMetadata",
			"AddRelationship",
		]);

		const tradeSummary = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Trade",
			concept_name: "Trade",
			layer: "staged",
			has_staged_updates: true,
			candidate_ids: ["cand-trade-core"],
			pending_confirmation_count: 1,
		});
		const enumSummary = mkSummary({
			concept_uri: "urn:opendv:enum:Ccy",
			concept_name: "CurrencyCodes",
			layer: "staged",
			has_staged_updates: true,
			item_kind: "enumeration",
			code_count: 2,
			candidate_ids: ["cand-enum-ccy"],
		});
		const tradeDetail = mkDetail(tradeSummary, {
			staged_ops: [
				{
					op_type: "AddConcept",
					concept_uri: tradeSummary.concept_uri,
					concept_name: "Trade",
					description: "Trade",
					key_authority_tier: "TIER_2_ENTERPRISE_SOR",
					rationale: "core",
				},
			],
			tentative_items: [
				{
					candidate_id: "cand-tent-ccy",
					ops: [
						{
							op_type: "AddTableBinding",
							concept_uri: tradeSummary.concept_uri,
							binding: {
								source_id: "src1",
								table_id: "src1:trades",
								col_name: "settlement_currency",
								attribute_name: "settlement_currency",
							},
							rationale: "tentative",
						},
					],
					match: {
						table_id: "src1:trades",
						col_name: "settlement_currency",
						suggested_target_uri: "urn:std:Ccy",
						suggested_label: "Currency",
						confidence_point: 0.64,
						confidence_lower: 0.54,
						confidence_upper: 0.74,
						review_reason: "Ambiguous match between Currency and AccountCcy",
						sample_values: ["USD", "EUR"],
					},
				},
			],
		});
		const enumDetail = mkDetail(enumSummary, {
			item_kind: "enumeration",
			code_count: 2,
		});

		const stagedCandidates = [
			{
				candidate_id: "cand-trade-core",
				concept_uri: tradeSummary.concept_uri,
				concept_name: "Trade",
				op_type: "AddConcept",
				grounding_path: "PATH_B1",
				status: "PENDING_REVIEW",
				requires_confirmation: false,
				staged_ops: tradeDetail.staged_ops,
			},
			{
				candidate_id: "cand-tent-ccy",
				concept_uri: tradeSummary.concept_uri,
				concept_name: "Trade",
				op_type: "AddTableBinding",
				grounding_path: "PATH_B1",
				status: "PENDING_REVIEW",
				requires_confirmation: true,
				staged_ops: tradeDetail.tentative_items?.[0]?.ops ?? [],
			},
			{
				candidate_id: "cand-enum-ccy",
				concept_uri: enumSummary.concept_uri,
				concept_name: "CurrencyCodes",
				op_type: "AddEnumeration",
				grounding_path: "PATH_B1",
				status: "PENDING_REVIEW",
				requires_confirmation: false,
				staged_ops: [
					{
						op_type: "AddEnumeration",
						enumeration: {
							enum_uri: enumSummary.concept_uri,
							enumeration_name: "CurrencyCodes",
							target_reference_table: "ref_ccy",
							codes: { USD: "US Dollar", EUR: "Euro" },
							description: "Currency",
						},
						rationale: "enum",
					},
				],
			},
			{
				candidate_id: "cand-b2-other",
				concept_uri: "urn:opendv:custody_ops:Other",
				concept_name: "Other",
				op_type: "AddConcept",
				grounding_path: "PATH_B2",
				status: "PENDING_REVIEW",
				requires_confirmation: false,
				staged_ops: [
					{
						op_type: "AddConcept",
						concept_uri: "urn:opendv:custody_ops:Other",
						concept_name: "Other",
						description: "Other",
						key_authority_tier: "TIER_3_LOCAL_SCOPED",
						rationale: "b2",
					},
				],
			},
		];

		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [tradeSummary, enumSummary],
						page: { limit: 50, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes(encodeURIComponent(tradeSummary.concept_uri))) {
				return new Response(JSON.stringify(tradeDetail));
			}
			if (url.includes(encodeURIComponent(enumSummary.concept_uri))) {
				return new Response(JSON.stringify(enumDetail));
			}
			if (url.endsWith("/ontology")) {
				return new Response(
					JSON.stringify({
						ontology: {
							ontology_version: "0.0.0",
							domain_namespace: "custody_ops",
							concepts: [],
							relationships: [],
							enumerations: [],
							column_exclusions: [],
						},
						staged_candidates: stagedCandidates,
						ontology_proposals: [],
						evolution_locks: null,
					}),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		// 1. OntologyExplorerTab hides "Edit" on enumeration and resets active "edit" tab -> "overview"
		useProjectStore.setState({
			ontologyState: {
				...createInitialOntologyState(),
				selectedConceptUri: tradeSummary.concept_uri,
			},
		});
		const exp = mount(
			createElement(OntologyExplorerTab, {
				projectId: "custody-w1",
				selectedUri: null,
				onSelectUri: () => undefined,
			}),
		);
		await flushUntil(
			() => exp.container.textContent?.includes("Edit") ?? false,
		);
		flushSync(() => findBtn(exp.container, "Edit", true)?.click());
		expect(exp.container.textContent).toContain("Attribute Description Editor");
		flushSync(() => findBtn(exp.container, "CurrencyCodes")?.click());
		await flushUntil(
			() =>
				exp.container.querySelector(".h2-serif")?.textContent?.trim() ===
					"CurrencyCodes" &&
				!exp.container
					.querySelector('[role="tablist"][aria-label="Concept Inspector"]')
					?.textContent?.includes("Edit"),
		);
		const tabLabels = Array.from(
			exp.container.querySelectorAll(
				'[role="tablist"][aria-label="Concept Inspector"] button[role="tab"]',
			),
		).map((b) => b.textContent?.trim() ?? "");
		expect(tabLabels).not.toContain("Edit");
		const overviewTab = exp.container.querySelector(
			'[role="tablist"][aria-label="Concept Inspector"] button[role="tab"][aria-selected="true"]',
		);
		expect(overviewTab?.textContent?.trim()).toBe("Overview");
		exp.unmount();

		// 2. ExtractedEvidenceTab: Accept All Ready excludes PATH_B2 + requires_confirmation, confirms tentative & undoes
		useProjectStore.setState({
			ontologyBundle: {
				staged_candidates: stagedCandidates,
			} as unknown as ProjectState["active_ontology_rev_id"] & never,
			ontologyState: {
				...createInitialOntologyState(),
				selectedConceptUri: tradeSummary.concept_uri,
			},
		});
		const ev = mount(
			createElement(ExtractedEvidenceTab, { projectId: "custody-w1" }),
		);
		await flushUntil(
			() =>
				(ev.container.textContent?.includes("Accept All Ready (2)") &&
					ev.container.textContent?.includes("Code List / Reference Table") &&
					ev.container.textContent?.includes(
						"2 item(s) need individual confirmation",
					)) ??
				false,
		);
		flushSync(() => findBtn(ev.container, "Accept All Ready (2)")?.click());
		await flushUntil(
			() =>
				useProjectStore.getState().ontologyState.committedProposalIds.length ===
				2,
		);
		const committedAfterBulk =
			useProjectStore.getState().ontologyState.committedProposalIds;
		expect(committedAfterBulk).toContain("cand-trade-core");
		expect(committedAfterBulk).toContain("cand-enum-ccy");
		expect(committedAfterBulk).not.toContain("cand-tent-ccy");
		expect(committedAfterBulk).not.toContain("cand-b2-other");

		// Confirm tentative card -> adds cand-tent-ccy, then Undo removes it
		await flushUntil(
			() => ev.container.textContent?.includes("settlement_currency") ?? false,
		);
		const confirmTentBtn = findBtn(ev.container, "Confirm", true);
		flushSync(() => confirmTentBtn?.click());
		expect(
			useProjectStore.getState().ontologyState.committedProposalIds,
		).toContain("cand-tent-ccy");
		const tentSection = ev.container.querySelector(
			'[aria-label="Needs Confirmation"]',
		) as unknown as HappyEl | null;
		const tentUndoBtn = tentSection
			? findBtn(tentSection, "Undo", true)
			: undefined;
		flushSync(() => tentUndoBtn?.click());
		expect(
			useProjectStore.getState().ontologyState.committedProposalIds,
		).not.toContain("cand-tent-ccy");
		const tentDismissBtn = tentSection
			? findBtn(tentSection, "Dismiss", true)
			: undefined;
		flushSync(() => tentDismissBtn?.click());
		expect(
			useProjectStore.getState().ontologyState.dismissedProposalIds,
		).toContain("cand-tent-ccy");
		flushSync(() =>
			(tentSection ? findBtn(tentSection, "Undo", true) : undefined)?.click(),
		);
		expect(
			useProjectStore.getState().ontologyState.dismissedProposalIds,
		).not.toContain("cand-tent-ccy");
		ev.unmount();
	});

	test("Phase 5: debounced preview w/ AbortController, YAML replace confirmation, manual non-BK bind, >=15 exclusion, ONT-GROUNDING waiver", async () => {
		const abortedSignals: boolean[] = [];
		const previewCalls: { url: string; body: Record<string, unknown> }[] = [];
		let detailFetches = 0;
		const validateBodies: Record<string, unknown>[] = [];
		const commitBodies: Record<string, unknown>[] = [];

		const targetConcept = mkSummary({
			concept_uri: "urn:opendv:custody_ops:Account",
			concept_name: "Account",
			layer: "staged",
			has_staged_updates: true,
			candidate_ids: ["cand-acct-core"],
		});
		const enumSummary = mkSummary({
			concept_uri: "urn:opendv:enum:Ccy",
			concept_name: "CurrencyCodes",
			layer: "committed",
			item_kind: "enumeration",
			code_count: 2,
		});
		const targetDetail = mkDetail(targetConcept, {
			staged_ops: [
				{
					op_type: "AddConcept",
					concept_uri: targetConcept.concept_uri,
					concept_name: "Account",
					description: "Account",
					key_authority_tier: "TIER_2_ENTERPRISE_SOR",
					rationale: "staged acct",
				},
			],
		});

		const basePreviewResp: ColumnAccountabilityResp = {
			total_columns: 2,
			mapped_count: 0,
			staged_unaccepted_count: 0,
			needs_confirmation_count: 1,
			confirmed_exclusion_count: 0,
			suggested_exclusion_count: 0,
			unmapped_count: 1,
			commit_allowed: false,
			entries: [
				{
					source_id: "src-1",
					table_id: "trades",
					col_name: "settlement_currency",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: true,
					is_pii: false,
					state: "NEEDS_CONFIRMATION",
					tentative_candidate_id: "cand-tent-ccy",
					tentative_concept_uri: targetConcept.concept_uri,
					tentative_match: {
						table_id: "trades",
						col_name: "settlement_currency",
						suggested_label: "Currency",
						confidence_point: 0.64,
						confidence_lower: 0.54,
						confidence_upper: 0.74,
						review_reason: "Ambiguous match",
						sample_values: ["USD", "EUR"],
					},
				},
				{
					source_id: "src-1",
					table_id: "trades",
					col_name: "desk_code",
					sql_type: "VARCHAR",
					logical_type: "UTF8_STRING",
					nullable: true,
					is_pii: false,
					state: "UNMAPPED",
				},
			],
			freshness: mkFreshness(),
		};

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.includes("/ontology/accountability") && init?.method === "POST") {
				const body = JSON.parse(String(init.body ?? "{}")) as Record<
					string,
					unknown
				>;
				previewCalls.push({ url, body });
				init.signal?.addEventListener("abort", () => {
					abortedSignals.push(true);
				});
				const ops =
					(body.operations as { op_type?: string }[] | undefined) ?? [];
				const exs =
					(body.confirmed_exclusions as { col_name: string }[] | undefined) ??
					[];
				const hasManual = ops.some((o) => o.op_type === "AddTableBinding");
				return new Response(
					JSON.stringify({
						...basePreviewResp,
						mapped_count: hasManual ? 2 : 0,
						needs_confirmation_count: hasManual ? 0 : 1,
						confirmed_exclusion_count: exs.length,
						unmapped_count: hasManual || exs.length > 0 ? 0 : 1,
						commit_allowed: hasManual && exs.length >= 0,
						entries: (basePreviewResp.entries ?? []).map((e) =>
							hasManual
								? { ...e, state: "MAPPED" }
								: exs.some((ex) => ex.col_name === e.col_name)
									? {
											...e,
											state: "CONFIRMED_EXCLUSION",
											exclusion: exs.find((ex) => ex.col_name === e.col_name),
										}
									: e,
						),
					}),
				);
			}
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [targetConcept, enumSummary],
						page: { limit: 200, offset: 0, total: 2, has_more: false },
						freshness: mkFreshness(),
					}),
				);
			}
			if (url.includes(encodeURIComponent(targetConcept.concept_uri))) {
				detailFetches += 1;
				return new Response(JSON.stringify(targetDetail));
			}
			if (url.endsWith("/ontology/validate") && init?.method === "POST") {
				validateBodies.push(
					JSON.parse(String(init.body)) as Record<string, unknown>,
				);
				return new Response(
					JSON.stringify({
						valid: true,
						diagnostics: [
							{
								gate: "ONT",
								rule_id: "ONT-GROUNDING",
								severity: "WARN",
								entity_name: targetConcept.concept_uri,
								concept_uri: targetConcept.concept_uri,
								waivable: true,
								message: "Low confidence grounding warning",
							},
						],
						proposed_bump: null,
					}),
				);
			}
			if (url.endsWith("/ontology/commit") && init?.method === "POST") {
				commitBodies.push(
					JSON.parse(String(init.body)) as Record<string, unknown>,
				);
				return new Response(
					JSON.stringify({
						revision_id: "ont-0.2.0",
						ontology_version: "0.2.0",
						committed_at: "2026-12-01T00:20:00Z",
						rationale: "Committed",
					}),
				);
			}
			if (url.endsWith("/projects/custody-w1")) {
				return new Response(
					JSON.stringify(mkProject({ active_ontology_rev_id: "ont-0.2.0" })),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		// 1. YAML draftChannel active -> clicking Exclude triggers YAML replace guard; manual Exclude enforces >=15 chars
		useProjectStore.setState({
			currentUrl: "/projects/custody-w1/concepts?tab=explorer",
			activeProject: mkProject({ active_ontology_rev_id: null }),
			accountabilityDrawerOpen: true,
			ontologyState: {
				...createInitialOntologyState(),
				draftChannel: "yaml_text",
				yamlText: "concepts:\n  - Account\n",
			},
		});
		const m = mount(createElement(BusinessConceptsPage));
		await flushUntil(
			() => m.container.textContent?.includes("settlement_currency") ?? false,
		);
		expect(previewCalls[0]?.body.yaml_text).toContain("Account");
		expect(m.container.textContent).toContain("Unsaved YAML edits");
		expect(findBtn(m.container, "Validate & Save")).toBeTruthy();

		// Open manual Bind on settlement_currency -> concept picker excludes CurrencyCodes enumeration
		const drawerStartFetches = detailFetches;
		const mapBtns = Array.from(m.container.querySelectorAll("button")).filter(
			(b) => b.textContent?.trim() === "Map to Concept",
		) as unknown as HTMLButtonElement[];
		flushSync(() => mapBtns[0]?.click());
		const selectEl = m.container.querySelector(
			'select[aria-label="Target concept for settlement_currency"]',
		) as unknown as HTMLSelectElement;
		expect(selectEl).toBeTruthy();
		expect(selectEl.textContent).toContain("Account");
		expect(selectEl.textContent).not.toContain("CurrencyCodes");

		// Bind triggers detail lookup + YAML replace guard -> Replace & Apply clears yamlText & adds AddAttribute + AddTableBinding + dismisses cand-tent-ccy
		const bindBtn = findBtn(m.container, "Bind", true);
		flushSync(() => bindBtn?.click());
		await flushUntil(
			() =>
				m.container.textContent?.includes(
					"Unsaved YAML edits will be replaced by queued actions",
				) ?? false,
		);
		expect(detailFetches - drawerStartFetches).toBe(1);
		flushSync(() => findBtn(m.container, "Replace & Apply", true)?.click());
		const stAfterBind = useProjectStore.getState().ontologyState;
		expect(stAfterBind.draftChannel).toBe("operations");
		expect(stAfterBind.yamlText).toBe("");
		expect(stAfterBind.dismissedProposalIds).toContain("cand-tent-ccy");
		expect(stAfterBind.committedProposalIds).toContain("cand-acct-core");
		expect(
			stAfterBind.pendingOps.some(
				(op) =>
					op.op_type === "AddAttribute" &&
					op.attribute.name === "settlement_currency" &&
					op.attribute.is_business_key === false,
			),
		).toBe(true);
		expect(
			stAfterBind.pendingOps.some(
				(op) =>
					op.op_type === "AddTableBinding" &&
					op.binding.col_name === "settlement_currency" &&
					op.binding.attribute_name === "settlement_currency",
			),
		).toBe(true);

		// Open Exclude on desk_code -> verify < 15 chars disables button, >= 15 enables
		const excludeBtns = Array.from(
			m.container.querySelectorAll("button"),
		).filter(
			(b) => b.textContent?.trim() === "Exclude",
		) as unknown as HTMLButtonElement[];
		flushSync(() => excludeBtns[excludeBtns.length - 1]?.click());
		const ratInput = m.container.querySelector(
			'input[aria-label="Exclusion rationale for desk_code"]',
		) as unknown as HTMLInputElement;
		const setNativeValue = (el: HTMLInputElement, val: string) => {
			const setter = Object.getOwnPropertyDescriptor(
				win.HTMLInputElement.prototype,
				"value",
			)?.set;
			setter?.call(el, val);
			el.dispatchEvent(new Event("input", { bubbles: true }));
		};
		flushSync(() => setNativeValue(ratInput, "too short"));
		const confirmExBtn = findBtn(m.container, "Confirm Exclude", true);
		expect(confirmExBtn?.disabled).toBe(true);
		flushSync(() =>
			setNativeValue(ratInput, "Legacy technical code excluded by steward"),
		);
		expect(findBtn(m.container, "Confirm Exclude", true)?.disabled).toBe(false);
		flushSync(() => findBtn(m.container, "Confirm Exclude", true)?.click());
		expect(
			useProjectStore
				.getState()
				.ontologyState.confirmedExclusions.some(
					(ex) =>
						ex.col_name === "desk_code" && ex.category === "user_excluded",
				),
		).toBe(true);

		// Wait for debounced preview update -> ONT-GROUNDING waiver flow
		await flushUntil(() => previewCalls.length >= 2);
		expect(previewCalls.length).toBeGreaterThanOrEqual(2);
		flushSync(() => findBtn(m.container, "Validate & Save")?.click());
		await flushUntil(
			() =>
				m.container.textContent?.includes(
					"Low-Confidence Grounding Waiver Required (ONT-GROUNDING)",
				) ?? false,
		);
		const waiverInput = m.container.querySelector(
			'input[aria-label="Grounding waiver rationale"]',
		) as unknown as HTMLInputElement;
		flushSync(() => setNativeValue(waiverInput, "short rationale"));
		expect(
			findBtn(m.container, "Confirm Grounding Waiver & Save", true)?.disabled,
		).toBe(true);
		flushSync(() =>
			setNativeValue(
				waiverInput,
				"Steward confirmed domain validity with SME evidence",
			),
		);
		expect(
			findBtn(m.container, "Confirm Grounding Waiver & Save", true)?.disabled,
		).toBe(false);
		flushSync(() =>
			findBtn(m.container, "Confirm Grounding Waiver & Save", true)?.click(),
		);
		await flushUntil(() => commitBodies.length === 1);
		expect(commitBodies[0]?.waive_quarantine).toBe(false);
		expect(commitBodies[0]?.low_confidence_grounding_waiver).toBe(true);
		expect(commitBodies[0]?.low_confidence_waiver_concepts).toEqual([
			targetConcept.concept_uri,
		]);
		expect(commitBodies[0]?.grounding_rationale).toBe(
			"Steward confirmed domain validity with SME evidence",
		);
		void abortedSignals;
		m.unmount();
	});

	test("Phase 5 regression: mergeOntologyOpsDeduped coalesces multi-run AddAttribute variants by (concept_uri, attr.name)", () => {
		const merged = mergeOntologyOpsDeduped(
			[
				{
					op_type: "AddAttribute",
					concept_uri: "urn:opendv:finance:Trades",
					attribute: {
						name: "custodian_bic",
						logical_type: "UTF8_STRING",
						sql_type_hint: "VARCHAR",
						nullable: true,
						is_business_key: false,
						is_pii: false,
						enum_uri: "urn:opendv:enum:sample_accounts",
					},
					rationale: "run 1",
				},
			],
			[
				{
					op_type: "AddAttribute",
					concept_uri: "urn:opendv:finance:Trades",
					attribute: {
						name: "custodian_bic",
						logical_type: "UTF8_STRING",
						sql_type_hint: "VARCHAR",
						nullable: true,
						is_business_key: false,
						is_pii: false,
						enum_uri: "urn:opendv:enum:custodians",
					},
					rationale: "run 2",
				},
			],
		);
		expect(merged.length).toBe(1);
		if (merged[0]?.op_type === "AddAttribute") {
			expect(merged[0].attribute.enum_uri).toBe("urn:opendv:enum:custodians");
		}
	});

	test("ConceptAttributeInspector matches concept-level table_bindings with attribute_name: null by col_name", () => {
		const conceptUri = "urn:opendv:finance:Custodians";
		const detail: OntologyConceptDetailResp = {
			freshness: mkFreshness(),
			summary: mkSummary({
				concept_uri: conceptUri,
				concept_name: "Custodians",
				layer: "committed",
				has_staged_updates: false,
				attr_count: 2,
				rel_count: 0,
				binding_count: 1,
				candidate_ids: [],
			}),
			item_kind: "concept",
			code_count: 0,
			description: "Custodian bank",
			synonyms: [],
			attributes: [
				{
					name: "custodian_bic",
					logical_type: "UTF8_STRING",
					sql_type_hint: "VARCHAR",
					nullable: false,
					is_business_key: true,
					is_pii: false,
					origin: "committed",
				},
				{
					name: "custodian_name",
					logical_type: "UTF8_STRING",
					sql_type_hint: "VARCHAR",
					nullable: true,
					is_business_key: false,
					is_pii: false,
					origin: "committed",
				},
			],
			relationships: [],
			table_bindings: [
				{
					source_id: "src-1",
					table_id: "src-1:custodians",
					col_name: "custodian_bic",
					attribute_name: null,
					match_confidence: "exact_column",
				},
			],
			document_citations: [],
			neighbor_uris: [],
			scoped_yaml: "",
			has_staged_updates: false,
			staged_ops: [],
			grounding_path: "PATH_B1",
			bm25_score: 0.9,
			external_mappings: [],
			mcp_evidence: [],
		};
		const m = mount(
			createElement(ConceptAttributeInspector, {
				detail,
				mode: "overview",
			}),
		);
		try {
			expect(m.container.textContent).toContain(
				"src-1:custodians.custodian_bic",
			);
			const rows = Array.from(m.container.querySelectorAll("tbody tr"));
			expect(rows[0]?.textContent).toContain("src-1:custodians.custodian_bic");
			expect(rows[1]?.textContent).toContain("—");
		} finally {
			m.unmount();
		}
	});
});

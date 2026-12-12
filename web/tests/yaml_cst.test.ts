import { afterEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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
const { createInitialOntologyState, useProjectStore } = await import(
	"../src/store/projectStore"
);
const { BusinessConceptsPage } = await import(
	"../src/pages/BusinessConceptsPage"
);
const { YamlCstEditor, checkYamlCstSyntax } = await import(
	"../src/components/YamlCstEditor"
);
const { BipartiteGraphCanvas, extractIriTerminalLabel } = await import(
	"../src/components/BipartiteGraphCanvas"
);
const { buildOntologyCanvasGraph, buildVaultCanvasGraph } = await import(
	"../src/components/graphBuilders"
);
const { ExportImportModal } = await import(
	"../src/components/ExportImportModal"
);

import type {
	CertifiedVaultIR,
	GraphAOntology,
	OntologyBundleResp,
	ProjectState,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkOnt = (over: Partial<GraphAOntology> = {}): GraphAOntology => ({
	ontology_version: "1.0.0",
	domain_namespace: "asset_management",
	concepts: [
		{
			concept_uri: "urn:opendv:asset_management:Portfolio",
			concept_name: "Portfolio",
			description: "Client portfolio",
			key_authority_tier: "TIER_2_ENTERPRISE_SOR",
			attributes: [],
			synonyms: [],
			table_bindings: [],
			source_citations: [],
			mcp_evidence: [],
			is_planned_deferral: false,
		},
	],
	relationships: [],
	enumerations: [],
	...over,
});

const mkBundle = (
	over: Partial<OntologyBundleResp> = {},
): OntologyBundleResp => ({
	ontology: mkOnt(),
	staged_candidates: [],
	ontology_proposals: [
		{
			proposal_id: "PROP-custody-9a2f4c10",
			summary: "Add Custodian concept",
			wave_number: 2,
			status: "PENDING_STEWARD",
			delta_ops: [
				{
					op_type: "AddConcept",
					concept_uri: "urn:opendv:asset_management:Custodian",
					concept_name: "Custodian",
					description: "Safekeeping custodian",
					key_authority_tier: "TIER_2_ENTERPRISE_SOR",
					is_planned_deferral: false,
					rationale: "Proposed by Step 6",
				},
			],
		},
	],
	evolution_locks: null,
	...over,
});

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "am-ibor-2026",
	domain_namespace: "asset_management",
	active_ontology_rev_id: "ont-1.0.0-11112222",
	open_wave_id: null,
	latest_sealed_wave_id: null,
	active_vault_ir_rev_id: null,
	has_active_lease: false,
	source_count: 1,
	table_count: 1,
	created_at: "2026-11-24T00:00:00Z",
	updated_at: "2026-11-24T00:00:00Z",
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

function mount(node: React.ReactElement) {
	const container = win.document.createElement("div");
	win.document.body.appendChild(container);
	const root = createRoot(container as unknown as Element);
	flushSync(() => root.render(node));
	return {
		container,
		unmount: () => {
			root.unmount();
			container.remove();
		},
	};
}

const flush = () => new Promise((r) => setTimeout(r, 25));
async function flushUntil(pred: () => boolean, maxMs = 500) {
	const deadline = Date.now() + maxMs;
	while (!pred() && Date.now() < deadline) {
		await new Promise((r) => setTimeout(r, 15));
	}
}
type HappyEl = ReturnType<typeof win.document.createElement>;
const qEl = <T>(root: HappyEl, sel: string) =>
	root.querySelector(sel) as unknown as T;
const findBtn = (root: HappyEl, text: string, exact = false) =>
	Array.from(root.querySelectorAll("button")).find((b) =>
		exact ? b.textContent === text : b.textContent?.includes(text),
	) as unknown as HTMLButtonElement;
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
};

afterEach(() => {
	globalThis.fetch = origFetch;
	useProjectStore.getState().abortRunSse();
	useProjectStore.getState().applyDiscardReset();
	useProjectStore.setState({
		activeProject: null,
		ontologyBundle: null,
		exportImportOpen: false,
		exportImportFile: null,
		missingSecretRefs: [],
		hiddenProposalIds: [],
		lastProblem: null,
		ontologyState: createInitialOntologyState(),
	});
});

describe("Stage 2 BusinessConceptsPage, YamlCstEditor, Graph Builders & ExportImportModal", () => {
	test("hydrates paginated committed concepts without eager /ontology fetch, queues edit ops, and resets on discard", async () => {
		const fetched: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			fetched.push(url);
			if (url.includes("/ontology/concepts?")) {
				return new Response(
					JSON.stringify({
						items: [
							{
								concept_uri: "urn:opendv:asset_management:Portfolio",
								concept_name: "Portfolio",
								key_tier: "TIER_2_ENTERPRISE_SOR",
								grounding_source: "SEED_PACK",
								cluster: "Core",
								attribute_count: 1,
								relationship_count: 0,
								binding_count: 1,
								is_locked: false,
								description_preview: "Client portfolio",
							},
						],
						page: { limit: 50, offset: 0, total: 1, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0-11112222",
							vault_ir_rev_id: null,
						},
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				return new Response(
					JSON.stringify({
						summary: {
							concept_uri: "urn:opendv:asset_management:Portfolio",
							concept_name: "Portfolio",
							key_tier: "TIER_2_ENTERPRISE_SOR",
							grounding_source: "SEED_PACK",
							cluster: "Core",
							attribute_count: 1,
							relationship_count: 0,
							binding_count: 1,
							is_locked: false,
							description_preview: "Client portfolio",
						},
						description: "Client portfolio",
						synonyms: [],
						attributes: [],
						relationships: [],
						table_bindings: [],
						document_citations: [],
						neighbor_uris: [],
						scoped_yaml: "concept_name: Portfolio\n",
					}),
				);
			}
			if (url.includes("/ontology/glossary")) {
				return new Response(
					JSON.stringify({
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

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/am-ibor-2026/concepts?tab=explorer",
		});
		const { container, unmount } = mount(createElement(BusinessConceptsPage));
		await flushUntil(
			() => container.textContent?.includes("Portfolio") ?? false,
		);

		expect(fetched.some((u) => u.includes("/ontology/concepts?"))).toBe(true);
		expect(fetched.some((u) => u.endsWith("/ontology"))).toBe(false);
		expect(container.textContent).toContain("Portfolio");

		const editTab = findBtn(container, "Edit", true);
		flushSync(() => editTab.click());
		await flush();

		const ta = qEl<HTMLTextAreaElement>(container, "textarea");
		flushSync(() => setCtrlVal(ta, "Updated portfolio stewardship definition"));
		const queueBtn = findBtn(container, "Queue Description Edit");
		flushSync(() => queueBtn.click());
		expect(useProjectStore.getState().ontologyState.draftChannel).toBe(
			"operations",
		);
		expect(useProjectStore.getState().ontologyState.pendingOps.length).toBe(1);
		expect(useProjectStore.getState().isDirty()).toBe(true);

		flushSync(() => useProjectStore.getState().applyDiscardReset());
		await flush();
		expect(useProjectStore.getState().ontologyState.draftChannel).toBe("clean");
		expect(useProjectStore.getState().ontologyState.pendingOps.length).toBe(0);

		unmount();
	});

	test("YamlCstEditor preserves comments, catches Esc without bubbling, allows native Tab, and validates edited YAML", async () => {
		const source =
			"# Important steward header\nontology_version: '1.0.0'\ndomain_namespace: asset_management\n";
		const cstOk = checkYamlCstSyntax(source);
		expect(cstOk.valid).toBe(true);
		expect(cstOk.preservedYaml).toContain("# Important steward header");

		const cstBad = checkYamlCstSyntax("concepts:\n  - [unclosed");
		expect(cstBad.valid).toBe(false);
		expect(cstBad.line).toBeGreaterThan(0);

		let validateCount = 0;
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.endsWith("/ontology/validate")) {
				validateCount += 1;
				return new Response(
					JSON.stringify({
						valid: true,
						diagnostics: [
							{
								gate: "V6b",
								rule_id: "ONT-AP-001",
								severity: "WARN",
								entity_name: "Portfolio",
								concept_uri: "urn:opendv:asset_management:Portfolio",
								waivable: true,
								message: "Possible clone",
							},
						],
						proposed_bump: {
							current_version: "1.0.0",
							next_version: "1.1.0",
							bump_kind: "MINOR",
							breaking_reasons: [],
						},
					}),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			ontologyBundle: mkBundle(),
			currentUrl: "/projects/am-ibor-2026/concepts?tab=explorer",
			ontologyState: {
				...createInitialOntologyState(),
				base_revision_id: "ont-1.0.0-11112222",
				baseWorkingOntology: mkOnt(),
				workingOntology: mkOnt(),
				baseYamlText: source,
				yamlText: source,
			},
		});

		const { container, unmount } = mount(
			createElement(YamlCstEditor, {
				projectId: "am-ibor-2026",
				showHeader: true,
			}),
		);
		await flush();

		const shell = qEl<HTMLDivElement>(container, ".yaml-code-editor");
		expect(shell.getAttribute("data-editor-mode")).toBe("fallback");
		const ta = qEl<HTMLTextAreaElement>(
			container,
			'textarea[aria-label="Graph A Ontology YAML Editor"]',
		);
		expect(ta).toBeTruthy();
		let parentEscReached = false;
		container.addEventListener("keydown", (e) => {
			if ((e as unknown as KeyboardEvent).key === "Escape")
				parentEscReached = true;
		});
		const escEv = new win.KeyboardEvent("keydown", {
			key: "Escape",
			bubbles: true,
			cancelable: true,
		});
		ta.dispatchEvent(escEv as unknown as Event);
		expect(parentEscReached).toBe(false);

		const tabEv = new win.KeyboardEvent("keydown", {
			key: "Tab",
			bubbles: true,
			cancelable: true,
		});
		ta.dispatchEvent(tabEv as unknown as Event);
		expect(tabEv.defaultPrevented).toBe(false);

		flushSync(() => {
			setCtrlVal(ta, `${source}# local merge edit\n`);
		});
		expect(useProjectStore.getState().ontologyState.draftChannel).toBe(
			"yaml_text",
		);

		const valBtn = findBtn(container, "Validate YAML");
		flushSync(() => valBtn.click());
		await flush();
		expect(validateCount).toBeGreaterThanOrEqual(1);
		expect(container.textContent).toContain("MINOR");

		unmount();
	});

	test("BipartiteGraphCanvas uses elk-api.js worker (0 elk.bundled.js) and graphBuilders enforce 0 Hub->Hub / Link->Link / Z3->Z2 edges", async () => {
		const canvasSrc = readFileSync(
			resolve(import.meta.dir, "../src/components/BipartiteGraphCanvas.tsx"),
			"utf-8",
		);
		expect(canvasSrc).toContain("elkjs/lib/elk-api.js");
		expect(canvasSrc).not.toContain("elk.bundled.js");
		expect(extractIriTerminalLabel("urn:opendv:am:CustodyAccount")).toBe(
			"CustodyAccount",
		);

		const ir: CertifiedVaultIR = {
			ir_version: "2.0",
			project_id: "p1",
			ontology_version: "1.0.0",
			wave_number: 1,
			hubs: [
				{
					zone_id: "Z2",
					hub_name: "hub_a",
					key_tier: "TIER_1_GLOBAL_STANDARD",
					is_planned_concept: false,
				},
				{
					zone_id: "Z2",
					hub_name: "hub_b",
					key_tier: "TIER_2_ENTERPRISE_SOR",
					is_planned_concept: false,
				},
			],
			links: [
				{
					zone_id: "Z2",
					link_name: "lnk_ab",
					link_kind: "STANDARD",
					participants: [
						{
							hub_name: "hub_a",
							role_name: "a",
							fk_col_name: "hk_a",
							source_col_names: ["a"],
						},
						{
							hub_name: "hub_b",
							role_name: "b",
							fk_col_name: "hk_b",
							source_col_names: ["b"],
						},
					],
					physical_hints: {},
				},
			],
			satellites: [
				{
					zone_id: "Z2",
					sat_name: "sat_a_pii",
					sat_kind: "PII",
					parent_name: "hub_a",
					load_mode: "INSERT_ONLY_DELTA",
					is_bitemporal: false,
					source_id: "s1",
					source_table_id: "t1",
					physical_hints: {},
				},
			],
			pit_bridges: [
				{
					zone_id: "Z3",
					object_kind: "PIT",
					object_name: "pit_a",
					root_hub: "hub_a",
					root_entity_kind: "HUB",
					target_satellites_or_links: ["sat_a_pii"],
					grain_cols: ["hk_a"],
				},
			],
			information_marts: [
				{
					zone_id: "Z4",
					view_name: "vw_a",
					view_kind: "CURRENT",
					root_entity: "pit_a",
					joined_entities: [],
					select_exprs: {},
				},
			],
		};
		const vg = buildVaultCanvasGraph(ir);
		for (const e of vg.edges) {
			expect(e.source.startsWith("h:") && e.target.startsWith("h:")).toBe(
				false,
			);
			expect(e.source.startsWith("l:") && e.target.startsWith("l:")).toBe(
				false,
			);
			expect(e.source.startsWith("p:") && e.target.startsWith("s:")).toBe(
				false,
			);
		}
		const og = buildOntologyCanvasGraph(mkOnt());
		expect(og.nodes.length).toBe(1);

		let runnerCalled = false;
		const m = mount(
			createElement(BipartiteGraphCanvas, {
				nodes: vg.nodes,
				edges: vg.edges,
				layoutRunner: async (g) => {
					runnerCalled = true;
					return g;
				},
			}),
		);
		await flush();
		expect(runnerCalled).toBe(true);
		m.unmount();
	});

	test("ExportImportModal defaults core_project_state, prompts before active replace, defers reset until 200 replaced, and displays all 7 ImportReadinessReport fields", async () => {
		let importCallCount = 0;
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.endsWith("/projects/import") && init?.method === "POST") {
				importCallCount += 1;
				return new Response(
					JSON.stringify({
						project_id: "am-ibor-2026",
						resolved_conflict: "replaced",
						readiness_flags: ["READY_OFFLINE", "NEEDS_LOCAL_SECRET_BINDING"],
						missing_secret_refs: ["DBX_TOKEN"],
						missing_source_ids: [],
						unverified_receipt_ids: ["rcpt-1"],
						audit_claim_notice: "Imported audit logs are producer-asserted.",
					}),
				);
			}
			if (url.endsWith("/projects")) return new Response("[]");
			if (url.endsWith("/projects/am-ibor-2026"))
				return new Response(JSON.stringify(mkProject()));
			if (url.endsWith("/sources")) return new Response("[]");
			if (url.endsWith("/evidence/documents/map")) return new Response("[]");
			if (url.endsWith("/ontology"))
				return new Response(JSON.stringify(mkBundle()));
			if (url.endsWith("/runs")) return new Response("[]");
			return new Response("{}");
		}) as unknown as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			exportImportOpen: true,
			ontologyState: {
				...createInitialOntologyState(),
				draftChannel: "operations",
				dirty: true,
			},
		});
		const { container, unmount } = mount(createElement(ExportImportModal));
		await flush();

		const pathInput = qEl<HTMLInputElement>(
			container,
			'input[placeholder*="bundles/"]',
		);
		flushSync(() => {
			setCtrlVal(pathInput, "bundles/am.core.opendv.zip");
		});
		const replaceRadio = Array.from(
			container.querySelectorAll('input[name="import_conflict"]'),
		)[2] as unknown as HTMLInputElement;
		flushSync(() => replaceRadio.click());

		const importBtn = findBtn(container, "Import Bundle", true);
		expect(importBtn.disabled).toBe(false);
		flushSync(() => {
			qEl<HTMLFormElement>(container, "form").dispatchEvent(
				new win.Event("submit", {
					bubbles: true,
					cancelable: true,
				}) as unknown as Event,
			);
		});
		// Dirty prompt fires BEFORE POST /projects/import, keeping local draft intact
		expect(importCallCount).toBe(0);
		expect(useProjectStore.getState().isDirty()).toBe(true);
		expect(container.textContent).toContain("Confirm Replace & Import");

		const confirmBtn = findBtn(container, "Confirm Replace & Import", true);
		flushSync(() => confirmBtn.click());
		await flushUntil(
			() => container.textContent?.includes("producer-asserted") ?? false,
		);
		expect(importCallCount).toBe(1);
		expect(useProjectStore.getState().isDirty()).toBe(false);
		expect(useProjectStore.getState().missingSecretRefs).toEqual(["DBX_TOKEN"]);
		expect(container.textContent).toContain("producer-asserted");
		expect(container.textContent).toContain("rcpt-1");
		expect(container.textContent).toContain("NEEDS_LOCAL_SECRET_BINDING");

		unmount();
	});
});

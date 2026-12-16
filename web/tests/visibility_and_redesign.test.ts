import { afterEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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
const { createInitialDirtyFlags, createInitialOntologyState, useProjectStore } =
	await import("../src/store/projectStore");
const { compileGuideMarkdown, splitPipeRow } = await import(
	"../src/build-static"
);
const { ProjectsLandingPage } = await import(
	"../src/pages/ProjectsLandingPage"
);
const { ProjectHubPage } = await import("../src/pages/ProjectHubPage");
const { GuidePage } = await import("../src/pages/GuidePage");
const { GuideMarkdownView, sanitizeGuideUrl } = await import(
	"../src/components/GuideMarkdownView"
);
const { ModelingStrategyDialog } = await import(
	"../src/components/ModelingStrategyDialog"
);
const { OntologyExplorerTab } = await import(
	"../src/components/OntologyExplorerTab"
);
const { ExtractedEvidenceTab } = await import(
	"../src/components/ExtractedEvidenceTab"
);
const { VaultZoneExplorerTab } = await import(
	"../src/components/VaultZoneExplorerTab"
);
const { VaultScorecardTab } = await import(
	"../src/components/VaultScorecardTab"
);
const { VaultConstraintsTab } = await import(
	"../src/components/VaultConstraintsTab"
);
const { SampleRowProofTab } = await import(
	"../src/components/SampleRowProofTab"
);

import type { ProjectState } from "../src/api/openapi";

const origFetch = globalThis.fetch;

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "am-ibor-2026",
	domain_namespace: "asset_management",
	active_ontology_rev_id: "ont-1.0.0",
	open_wave_id: "wave-1",
	latest_sealed_wave_id: null,
	active_vault_ir_rev_id: "ir-wave-1",
	has_active_lease: false,
	source_count: 2,
	table_count: 4,
	created_at: "2026-01-01T00:00:00Z",
	updated_at: "2026-01-01T00:00:00Z",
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
			flushSync(() => root.unmount());
			container.remove();
		},
	};
}

async function flushUntil(pred: () => boolean, maxMs = 500) {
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

afterEach(() => {
	globalThis.fetch = origFetch;
	useProjectStore.setState({
		currentUrl: "/",
		lastWorkspaceUrl: "/",
		activeProject: null,
		projectsSummary: [],
		sources: [],
		documentMaps: [],
		ontologyBundle: null,
		vaultIr: null,
		dirtyFlags: createInitialDirtyFlags(),
		ontologyState: createInitialOntologyState(),
	});
});

describe("Redesign Views · Landing, Hub, Strategy, Stages 2-3 & Built-In Guide", () => {
	test("ProjectsLandingPage empty/filter/Guide CTAs and ProjectHubPage auto-forward vs stay", async () => {
		globalThis.fetch = (async () =>
			new Response("[]")) as unknown as typeof fetch;

		useProjectStore.setState({ projectsSummary: [] });
		const emptyM = mount(createElement(ProjectsLandingPage));
		await new Promise((r) => setTimeout(r, 20));
		expect(emptyM.container.textContent).toContain(
			"Open-DV Data Vault Workbench",
		);
		const whitepaperBtn = findBtn(
			emptyM.container,
			"Open Technical Whitepaper →",
		);
		expect(whitepaperBtn).toBeTruthy();
		flushSync(() => whitepaperBtn?.click());
		expect(useProjectStore.getState().currentUrl).toBe("/guide?tab=whitepaper");
		emptyM.unmount();

		useProjectStore.setState({
			currentUrl: "/",
			projectsSummary: [
				{
					project_id: "am-ibor-2026",
					domain_namespace: "asset_management",
					updated_at: "2026-01-02T00:00:00Z",
				},
				{
					project_id: "retail-bank",
					domain_namespace: "banking",
					updated_at: "2026-01-01T00:00:00Z",
				},
			],
		});
		const listM = mount(createElement(ProjectsLandingPage));
		await new Promise((r) => setTimeout(r, 20));
		const search = listM.container.querySelector(
			'input[aria-label="Search projects"]',
		) as unknown as HTMLInputElement;
		expect(search).toBeTruthy();
		Object.getOwnPropertyDescriptor(
			win.HTMLInputElement.prototype,
			"value",
		)?.set?.call(search, "retail");
		search.dispatchEvent(
			new win.Event("input", { bubbles: true }) as unknown as Event,
		);
		expect(listM.container.textContent).toContain("retail-bank");
		listM.unmount();

		// Brand-new empty project auto-forwards to /setup
		useProjectStore.setState({
			currentUrl: "/projects/fresh-proj",
			sources: [],
			activeProject: mkProject({
				project_id: "fresh-proj",
				source_count: 0,
				active_ontology_rev_id: null,
				active_vault_ir_rev_id: null,
				latest_sealed_wave_id: null,
			}),
		});
		const hubNew = mount(createElement(ProjectHubPage));
		await flushUntil(
			() =>
				useProjectStore.getState().currentUrl === "/projects/fresh-proj/setup",
		);
		expect(useProjectStore.getState().currentUrl).toBe(
			"/projects/fresh-proj/setup",
		);
		hubNew.unmount();

		// Existing project stays on hub with 4-stage cards
		useProjectStore.setState({
			currentUrl: "/projects/am-ibor-2026",
			activeProject: mkProject(),
		});
		const hubExist = mount(createElement(ProjectHubPage));
		await new Promise((r) => setTimeout(r, 20));
		expect(hubExist.container.textContent).toContain("1. Setup & Data");
		expect(hubExist.container.textContent).toContain("4. Compile & Export");
		hubExist.unmount();
	});

	test("ModelingStrategyDialog saves modeling preferences via PATCH /projects/:id/settings", async () => {
		const captured: { body: Record<string, unknown> | null } = { body: null };
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (url.endsWith("/settings") && init?.method === "PATCH") {
				captured.body = JSON.parse(String(init.body)) as Record<
					string,
					unknown
				>;
				return new Response(JSON.stringify(mkProject()));
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		let saved = false;
		const m = mount(
			createElement(ModelingStrategyDialog, {
				open: true,
				projectId: "am-ibor-2026",
				policy: "balanced",
				preferences: undefined,
				realRowProving: true,
				provingSampleRows: 200,
				onClose: () => undefined,
				onSaved: () => {
					saved = true;
				},
			}),
		);
		const dlg = m.container.querySelector("dialog");
		expect(dlg?.hasAttribute("open")).toBe(true);
		const saveBtn = findBtn(m.container, "Save Strategies");
		expect(saveBtn).toBeTruthy();
		flushSync(() => saveBtn?.click());
		await flushUntil(() => saved);
		expect(captured.body).toBeTruthy();
		expect(captured.body?.modeling_preferences).toBeTruthy();
		expect(captured.body?.real_row_proving).toBe(true);
		m.unmount();
	});

	test("Stage 2 OntologyExplorerTab & ExtractedEvidenceTab paginate without eager /ontology dump", async () => {
		const fetched: string[] = [];
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			fetched.push(url);
			if (url.includes("/ontology/concepts?")) {
				const isStaged = url.includes("layer=staged");
				return new Response(
					JSON.stringify({
						items: [
							{
								concept_uri: isStaged
									? "urn:opendv:am:MarginCall"
									: "urn:opendv:am:Account",
								concept_name: isStaged ? "MarginCall" : "Account",
								key_tier: "TIER_2_ENTERPRISE_SOR",
								grounding_source: isStaged ? "INFERRED" : "FIBO",
								cluster: "Core",
								layer: isStaged ? "staged" : "committed",
								has_staged_updates: false,
								attribute_count: 2,
								relationship_count: 1,
								binding_count: 1,
								is_locked: false,
								description_preview: "Test preview",
							},
						],
						page: {
							limit: 50,
							offset: 0,
							total: 1,
							has_more: false,
							facets: { cluster: { Core: 1 } },
						},
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: null,
						},
					}),
				);
			}
			if (url.includes("/ontology/concepts/")) {
				return new Response(
					JSON.stringify({
						summary: {
							concept_uri: "urn:opendv:am:Account",
							concept_name: "Account",
							key_tier: "TIER_2_ENTERPRISE_SOR",
							grounding_source: "FIBO",
							cluster: "Core",
							attribute_count: 2,
							relationship_count: 1,
							binding_count: 1,
							is_locked: false,
							description_preview: "Custody account",
						},
						description: "Custody account",
						synonyms: [],
						attributes: [],
						relationships: [],
						table_bindings: [],
						document_citations: [
							{
								doc_id: "doc-1",
								page_number: 1,
								verbatim_quote: "Custody account",
								occurrence: 1,
							},
						],
						neighbor_uris: [],
						scoped_yaml: "concept_name: Account\n",
					}),
				);
			}
			if (
				url.includes("/ontology/citations/resolve") &&
				init?.method === "POST"
			) {
				return new Response(
					JSON.stringify({ matched: true, source_kind: "canonical_text" }),
				);
			}
			if (url.includes("/evidence/documents/doc-1/pages")) {
				return new Response(
					JSON.stringify([
						{
							doc_id: "doc-1",
							page_number: 1,
							masked_text: "Registered Custody account text.",
							is_scanned: false,
							scan_approved: true,
						},
					]),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const exp = mount(
			createElement(OntologyExplorerTab, {
				projectId: "am-ibor-2026",
				selectedUri: null,
				onSelectUri: () => undefined,
			}),
		);
		await flushUntil(
			() => exp.container.textContent?.includes("Account") ?? false,
		);
		expect(fetched.some((u) => u.endsWith("/ontology"))).toBe(false);
		expect(fetched.some((u) => u.includes("layer=all"))).toBe(true);
		expect(exp.container.textContent).toContain("Account");
		expect(exp.container.textContent).toContain("Committed");
		exp.unmount();

		const ev = mount(
			createElement(ExtractedEvidenceTab, { projectId: "am-ibor-2026" }),
		);
		await flushUntil(
			() => ev.container.textContent?.includes("MarginCall") ?? false,
		);
		expect(fetched.some((u) => u.includes("layer=staged"))).toBe(true);
		expect(ev.container.textContent).toContain("MarginCall");
		expect(ev.container.textContent).toContain("Needs Review");
		ev.unmount();
	});

	test("Stage 3 ZoneExplorer, Scorecard, Constraints & SampleRowProofTab render live endpoints", async () => {
		const posted: string[] = [];
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			if (init?.method === "POST") posted.push(url);
			if (url.includes("/vault/entities?")) {
				return new Response(
					JSON.stringify({
						items: [
							{
								entity_name: "hub_account",
								zone_id: "Z2",
								dv_role: "hub",
								wave_tag: null,
								col_count: 3,
								is_pii: false,
								is_planned_concept: false,
							},
						],
						page: { limit: 50, offset: 0, total: 1, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
						},
					}),
				);
			}
			if (url.includes("/vault/entities/hub_account")) {
				return new Response(
					JSON.stringify({
						summary: {
							entity_name: "hub_account",
							zone_id: "Z2",
							dv_role: "hub",
							wave_tag: null,
							col_count: 3,
							is_pii: false,
							is_planned_concept: false,
						},
						columns: [],
						dialect: "duckdb",
						neighbor_entities: [],
						why_plain_english: "Core hub for client accounts.",
						query_hint_sql: "SELECT * FROM hub_account;",
						scoped_ddl: "CREATE TABLE hub_account (hk_account TEXT);",
						scoped_dml: "",
						scoped_ir_json: {},
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
						},
					}),
				);
			}
			if (url.includes("/vault/scorecard")) {
				return new Response(
					JSON.stringify({
						summary_counts: { PASS: 10, FAIL: 1 },
						checks: [
							{
								gate: "V6b",
								rule_id: "DV-AP-004",
								status: "FAIL",
								severity: "WARN",
								title: "Wide satellite detected",
								plain_reason: "High churn mixed with slow attributes",
								entity_refs: ["sat_account_profile"],
								waivable: true,
							},
						],
						page: { limit: 50, offset: 0, total: 1, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
						},
					}),
				);
			}
			if (url.endsWith("/vault/waivers") && init?.method === "POST") {
				return new Response(JSON.stringify({ waiver_id: "w-1" }));
			}
			if (url.includes("/vault/constraints")) {
				return new Response(
					JSON.stringify({
						report: {
							schema_version: 1,
							ir_sha256: "abc",
							wave_number: 1,
							input_coverage: {
								ratio: 1,
								has_profiles: true,
								has_ontology: true,
								has_symbolic_verifier: true,
								has_matched_v6_prover: true,
								has_matched_v8_horizon: false,
								missing_inputs: [],
							},
							risk_count: 1,
							commitment_count: 0,
							by_blast_radius: { NEW_STRUCTURE_REQUIRED: 1 },
							findings: [],
							evo_guarantees: [],
							horizon_summary: {
								status: "NOT_RUN",
								run_id: "run6-1",
								verdict: null,
							},
						},
						items: [
							{
								finding_id: "f-1",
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
								summary: "Unbounded attribute fanout",
								breaking_business_shape: "Mixed change cadence",
								impact: "Rewrite required for multi-active keys",
								recommended_action: "Split high-churn columns",
								governance_status: "ACTIVE",
							},
						],
						page: { limit: 50, offset: 0, total: 1, has_more: false },
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
						},
					}),
				);
			}
			if (url.endsWith("/vault/sample-proof") && init?.method === "POST") {
				return new Response(
					JSON.stringify({
						trace_id: "tr-1",
						cache_status: "COMPUTED",
						elapsed_ms: 14,
						badge_label: "REAL_MASKED",
						data_badge: "Real Masked Sample",
						included_tables: ["hub_account"],
						truncated_neighbors: false,
						row_links: [],
						tables: [
							{
								entity_name: "hub_account",
								zone_id: "Z2",
								dv_role: "hub",
								columns: ["hk_account", "acct_bk"],
								rows: [{ hk_account: "h-001", acct_bk: "A-900" }],
							},
						],
						freshness: {
							is_stale: false,
							stale_reasons: [],
							ontology_rev_id: "ont-1.0.0",
							vault_ir_rev_id: "ir-wave-1",
						},
					}),
				);
			}
			return new Response("{}");
		}) as unknown as typeof fetch;

		const zm = mount(
			createElement(VaultZoneExplorerTab, {
				projectId: "am-ibor-2026",
				selectedEntity: "hub_account",
				onSelectEntity: () => undefined,
			}),
		);
		await flushUntil(
			() =>
				zm.container.textContent?.includes("Core hub for client accounts") ??
				false,
		);
		expect(zm.container.textContent).toContain("hub_account");
		zm.unmount();

		const sm = mount(
			createElement(VaultScorecardTab, { projectId: "am-ibor-2026" }),
		);
		await flushUntil(
			() => sm.container.textContent?.includes("DV-AP-004") ?? false,
		);
		expect(sm.container.textContent).toContain("Wide satellite detected");
		sm.unmount();

		const fm = mount(
			createElement(VaultConstraintsTab, { projectId: "am-ibor-2026" }),
		);
		await flushUntil(
			() =>
				fm.container.textContent?.includes("Unbounded attribute fanout") ??
				false,
		);
		expect(fm.container.textContent).toContain("Run Horizon Review (V8)");
		fm.unmount();

		const pm = mount(
			createElement(SampleRowProofTab, {
				projectId: "am-ibor-2026",
				defaultFocusEntity: "hub_account",
			}),
		);
		const form = pm.container.querySelector("form");
		expect(form).toBeTruthy();
		flushSync(() => {
			form?.dispatchEvent(
				new win.Event("submit", {
					bubbles: true,
					cancelable: true,
				}),
			);
		});
		await flushUntil(
			() => pm.container.textContent?.includes("A-900") ?? false,
		);
		expect(posted.some((u) => u.endsWith("/vault/sample-proof"))).toBe(true);
		expect(pm.container.textContent).toContain("A-900");
		pm.unmount();
	});

	test("Built-in Guide compiles Markdown AST, blocks unsafe URLs, and preserves workspace dirty state", async () => {
		const md = [
			"# Open-DV Guide",
			"",
			"Intro with [safe link](https://example.org/docs), [local](/guide?tab=whitepaper), and [bad](javascript:alert(1)).",
			"",
			"[diagram:pipeline]",
		].join("\n");
		const ast = compileGuideMarkdown(md);
		expect(
			ast.blocks.some((b) => b.kind === "diagram" && b.id === "pipeline"),
		).toBe(true);
		expect(sanitizeGuideUrl("javascript:alert(1)")).toBeNull();
		expect(sanitizeGuideUrl("data:text/html,hi")).toBeNull();
		expect(sanitizeGuideUrl("/guide?tab=intro")).toBe("/guide?tab=intro");
		expect(sanitizeGuideUrl("https://example.org/docs")).toBe(
			"https://example.org/docs",
		);

		const gm = mount(createElement(GuideMarkdownView, { blocks: ast.blocks }));
		const links = Array.from(gm.container.querySelectorAll("a"));
		expect(links.map((a) => a.getAttribute("href"))).toEqual([
			"https://example.org/docs",
			"/guide?tab=whitepaper",
		]);
		expect(gm.container.innerHTML).not.toContain("javascript:");
		gm.unmount();

		// Navigating to /guide and back preserves dirty state
		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/am-ibor-2026/concepts?tab=explorer",
			lastWorkspaceUrl: "/projects/am-ibor-2026/concepts?tab=explorer",
			ontologyState: {
				...createInitialOntologyState(),
				draftChannel: "operations",
				dirty: true,
			},
		});
		expect(useProjectStore.getState().navigate("/guide?tab=intro")).toBe(true);
		expect(useProjectStore.getState().pendingNav).toBeNull();
		expect(useProjectStore.getState().isDirty()).toBe(true);

		globalThis.fetch = (async () =>
			new Response(JSON.stringify(ast))) as unknown as typeof fetch;
		const gp = mount(createElement(GuidePage));
		await flushUntil(
			() => gp.container.textContent?.includes("Open-DV Guide") ?? false,
		);
		expect(gp.container.textContent).toContain("Open-DV Guide");
		const backBtn = findBtn(gp.container, "← Back to Workspace");
		expect(backBtn).toBeTruthy();
		flushSync(() => backBtn?.click());
		expect(useProjectStore.getState().currentUrl).toBe(
			"/projects/am-ibor-2026/concepts?tab=explorer",
		);
		expect(useProjectStore.getState().isDirty()).toBe(true);
		gp.unmount();
	});

	test("Shared Guide compiler enforces strict diagrams, backticked table pipes, and local-only URLs", () => {
		expect(splitPipeRow("| `a || b` | `'-1:^^'` |")).toEqual([
			"`a || b`",
			"`'-1:^^'`",
		]);
		expect(sanitizeGuideUrl("//evil.example/x")).toBeNull();
		expect(() =>
			compileGuideMarkdown("[diagram:bad_id]", { strictDiagrams: true }),
		).toThrow();
		expect(() =>
			compileGuideMarkdown("![x](https://cdn.example.com/a.png)", {
				strictLocalAssets: true,
			}),
		).toThrow();
		expect(() =>
			compileGuideMarkdown("[rel](relative/path.md)", {
				strictLocalAssets: true,
			}),
		).toThrow();
	});

	test("wide Workbench tables preserve readable columns and scroll inside .table-scroll-region", () => {
		const css = readFileSync(
			resolve(import.meta.dir, "../src/styles/tokens.css"),
			"utf-8",
		);
		expect(css).toMatch(/\.table-scroll-region\s*\{[^}]*overflow-x:\s*auto/);
		expect(css).toMatch(/\.responsive-table\s*\{[^}]*overflow-wrap:\s*normal/);
		expect(css).toMatch(/\.responsive-table th\s*\{[^}]*white-space:\s*nowrap/);
		expect(css).toMatch(
			/\.responsive-table td\.mono\s*\{[^}]*white-space:\s*nowrap/,
		);
	});
});

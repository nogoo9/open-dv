import { afterEach, describe, expect, test } from "bun:test";
import { Window } from "happy-dom";
import type { CertifiedVaultIR } from "../src/api/openapi";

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
	IS_REACT_ACT_ENVIRONMENT: true,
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
const { buildVaultCanvasGraph } = await import(
	"../src/components/graphBuilders"
);
const {
	LOD_ENTITY_THRESHOLD,
	buildLodNeighborhoodFromEntities,
	selectDefaultLodCenter,
} = await import("../src/components/lodGraphBuilders");
const { ColumnAccountabilityPanel } = await import(
	"../src/components/ColumnAccountabilityPanel"
);
const { LiveModelingProgressPanel } = await import(
	"../src/components/LiveModelingProgressPanel"
);
const { VaultScorecardTab } = await import(
	"../src/components/VaultScorecardTab"
);
const { VaultZoneExplorerTab } = await import(
	"../src/components/VaultZoneExplorerTab"
);

const origFetch = globalThis.fetch;

afterEach(() => {
	globalThis.fetch = origFetch;
	document.body.innerHTML = "";
	useProjectStore.setState({
		activeProject: null,
		activeStep6Run: null,
		modelingProgress: null,
		sseEvents: [],
		accountabilityDrawerOpen: false,
		dirtyFlags: createInitialDirtyFlags(),
		ontologyState: createInitialOntologyState(),
	});
});

async function flush(ticks = 6): Promise<void> {
	for (let i = 0; i < ticks; i += 1) {
		await new Promise((r) => setTimeout(r, 8));
	}
}

function mount(node: React.ReactElement) {
	const container = document.createElement("div");
	document.body.appendChild(container);
	const root = createRoot(container);
	flushSync(() => root.render(node));
	return {
		container,
		unmount: () => {
			flushSync(() => root.unmount());
			container.remove();
		},
	};
}

function makeLargeVaultIr(
	hubCount: number,
	satsPerHub: number,
): CertifiedVaultIR {
	const hubs = Array.from({ length: hubCount }, (_, i) => ({
		zone_id: "Z2" as const,
		hub_name: `hub_${String(i).padStart(3, "0")}`,
		key_tier: "TIER_1_GLOBAL_STANDARD" as const,
		is_planned_concept: false,
	}));
	// Give hub_002 and hub_001 identical highest degree via extra links to verify lexicographical tie-break
	const links = [
		{
			zone_id: "Z2" as const,
			link_name: "lnk_001_002",
			link_kind: "STANDARD" as const,
			participants: [
				{
					hub_name: "hub_001",
					role_name: "a",
					fk_col_name: "hk_1",
					source_col_names: ["id1"],
				},
				{
					hub_name: "hub_002",
					role_name: "b",
					fk_col_name: "hk_2",
					source_col_names: ["id2"],
				},
			],
			physical_hints: {},
		},
		{
			zone_id: "Z2" as const,
			link_name: "lnk_001_003",
			link_kind: "STANDARD" as const,
			participants: [
				{
					hub_name: "hub_001",
					role_name: "a",
					fk_col_name: "hk_1",
					source_col_names: ["id1"],
				},
				{
					hub_name: "hub_003",
					role_name: "c",
					fk_col_name: "hk_3",
					source_col_names: ["id3"],
				},
			],
			physical_hints: {},
		},
		{
			zone_id: "Z2" as const,
			link_name: "lnk_002_004",
			link_kind: "STANDARD" as const,
			participants: [
				{
					hub_name: "hub_002",
					role_name: "b",
					fk_col_name: "hk_2",
					source_col_names: ["id2"],
				},
				{
					hub_name: "hub_004",
					role_name: "d",
					fk_col_name: "hk_4",
					source_col_names: ["id4"],
				},
			],
			physical_hints: {},
		},
	];
	const satellites = hubs.flatMap((h) =>
		Array.from({ length: satsPerHub }, (_, j) => ({
			zone_id: "Z2" as const,
			sat_name: `sat_${h.hub_name}_${j}`,
			sat_kind: "STANDARD" as const,
			parent_name: h.hub_name,
			load_mode: "INSERT_ONLY_DELTA" as const,
			is_bitemporal: false,
			source_id: "src1",
			source_table_id: `tbl_${h.hub_name}`,
			physical_hints: {},
		})),
	);
	return {
		ir_version: "2.0",
		project_id: "lod-proj",
		ontology_version: "1.0.0",
		wave_number: 1,
		hubs,
		links,
		satellites,
	};
}

describe("WP-1B.6 Item 34: LOD Graph Virtualization, Pagination & Telemetry UI", () => {
	test("buildVaultCanvasGraph keeps <=150 entities direct and switches >150 entities to <=150-node Hub-Star LOD", () => {
		// <= 150 entities: direct canvas (no LOD mode)
		const smallIr = makeLargeVaultIr(10, 2); // 10 + 3 + 20 = 33 entities <= 150
		const smallGraph = buildVaultCanvasGraph(smallIr, {
			collapseOver40: false,
		});
		expect(smallGraph.lodApplied).toBeUndefined();
		expect(smallGraph.totalEntities).toBe(33);
		expect(smallGraph.nodes.length).toBe(33);

		// > 150 entities: LOD Cluster / Hub-Star capped <= 150 nodes, hub_001 selected over tied hub_002
		const largeIr = makeLargeVaultIr(80, 2); // 80 + 3 + 160 = 243 entities > 150
		expect(selectDefaultLodCenter(largeIr)).toBe("hub_001");
		const lodGraph = buildVaultCanvasGraph(largeIr);
		expect(lodGraph.lodApplied).toBe(true);
		expect(lodGraph.lodCenter).toBe("hub_001");
		expect(lodGraph.nodes.length).toBeLessThanOrEqual(LOD_ENTITY_THRESHOLD);
		expect(lodGraph.nodes.some((n) => n.id === "h:hub_001")).toBe(true);
		expect(lodGraph.nodes.some((n) => n.id === "l:lnk_001_002")).toBe(true);
		// Zero Hub->Hub or Link->Link edges
		for (const e of lodGraph.edges) {
			expect(e.source.startsWith("h:") && e.target.startsWith("h:")).toBe(
				false,
			);
			expect(e.source.startsWith("l:") && e.target.startsWith("l:")).toBe(
				false,
			);
		}
	});

	test("VaultZoneExplorerTab triggers lazy /vault/entities?lod_center=...&lod_hops=1 when total > 150", async () => {
		const requestedUrls: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			requestedUrls.push(url);
			if (url.includes("/vault/entities?")) {
				return new Response(
					JSON.stringify({
						freshness: {
							project_id: "p1",
							wave_id: "wave-001",
							wave_status: "OPEN",
							sources_fingerprint: "fp",
							is_stale: false,
							stale_reasons: [],
							elapsed_ms: 1,
						},
						page: {
							total: 220,
							limit: 50,
							offset: 0,
							has_more: true,
							facets: {},
						},
						items: [
							{
								entity_name: "hub_alpha",
								zone: "Z2",
								dv_role: "hub",
								col_count: 4,
								is_pii: false,
								plain_summary: "Alpha hub",
							},
							{
								entity_name: "sat_alpha",
								zone: "Z2",
								dv_role: "sat",
								parent_or_hub: "hub_alpha",
								col_count: 6,
								is_pii: false,
								plain_summary: "Alpha sat",
							},
						],
					}),
				);
			}
			if (url.includes("/vault/entities/")) {
				return new Response(
					JSON.stringify({
						freshness: {
							project_id: "p1",
							wave_id: "wave-001",
							wave_status: "OPEN",
							sources_fingerprint: "fp",
							is_stale: false,
							stale_reasons: [],
							elapsed_ms: 1,
						},
						summary: {
							entity_name: "hub_alpha",
							zone: "Z2",
							dv_role: "hub",
							col_count: 4,
							is_pii: false,
							plain_summary: "Alpha hub",
						},
						why_plain_english: "Core hub",
						query_hint_sql: "SELECT 1",
						columns: [],
						neighbor_entities: ["sat_alpha"],
						dialect: "duckdb",
						scoped_ddl: "CREATE TABLE hub_alpha (hk CHAR(64));",
						scoped_dml: "",
						scoped_ir_json: {},
					}),
				);
			}
			return new Response(JSON.stringify({}));
		}) as unknown as typeof fetch;

		const m = mount(
			createElement(VaultZoneExplorerTab, {
				projectId: "p1",
				selectedEntity: "hub_alpha",
				onSelectEntity: () => undefined,
			}),
		);
		await flush();
		const graphBtn = Array.from(m.container.querySelectorAll("button")).find(
			(b) => b.textContent?.includes("Zone Flow Graph"),
		);
		expect(graphBtn).toBeDefined();
		flushSync(() => graphBtn?.click());
		await flush();

		expect(
			requestedUrls.some(
				(u) => u.includes("lod_center=hub_alpha") && u.includes("lod_hops=1"),
			),
		).toBe(true);
		expect(m.container.textContent).toContain("LOD Hub-Star");
		m.unmount();
	});

	test("VaultZoneExplorerTab with selectedEntity=null on total>150 ignores page-1 bronze_001, selects highest-deg_in default_lod_center, and renders Hub<->Link lod_edges", async () => {
		const requestedUrls: string[] = [];
		const lodItems = [
			{
				entity_name: "hub_001",
				zone: "Z2" as const,
				dv_role: "hub" as const,
				col_count: 3,
				deg_in: 4,
				is_pii: false,
				is_planned_concept: false,
				plain_summary: "Hub 001",
			},
			{
				entity_name: "hub_002",
				zone: "Z2" as const,
				dv_role: "hub" as const,
				col_count: 8,
				deg_in: 4,
				is_pii: false,
				is_planned_concept: false,
				plain_summary: "Hub 002",
			},
			{
				entity_name: "lnk_001_002",
				zone: "Z2" as const,
				dv_role: "link" as const,
				col_count: 4,
				deg_in: 2,
				is_pii: false,
				is_planned_concept: false,
				plain_summary: "Link 001-002",
			},
			{
				entity_name: "sat_001",
				zone: "Z2" as const,
				dv_role: "sat" as const,
				parent_or_hub: "hub_001",
				col_count: 6,
				deg_in: 1,
				is_pii: false,
				is_planned_concept: false,
				plain_summary: "Sat 001",
			},
		];
		const lodEdges = [
			{
				edge_id: "hub_001->lnk_001_002",
				source_node_id: "hub_001",
				target_node_id: "lnk_001_002",
				match_confidence: "exact_column" as const,
			},
			{
				edge_id: "hub_002->lnk_001_002",
				source_node_id: "hub_002",
				target_node_id: "lnk_001_002",
				match_confidence: "exact_column" as const,
			},
			{
				edge_id: "hub_001->sat_001",
				source_node_id: "hub_001",
				target_node_id: "sat_001",
				match_confidence: "exact_column" as const,
			},
		];

		// Direct builder check: Link has zero orphan edges when lodEdges are supplied
		const built = buildLodNeighborhoodFromEntities(lodItems, {
			totalEntities: 220,
			lodCenter: "hub_001",
			lodEdges,
		});
		expect(built.edges.map((e) => `${e.source}->${e.target}`)).toEqual([
			"hub_001->lnk_001_002",
			"hub_002->lnk_001_002",
			"hub_001->sat_001",
		]);
		expect(
			built.edges.some(
				(e) => e.source === "hub_001" && e.target === "lnk_001_002",
			),
		).toBe(true);

		const mkFreshness = () => ({
			project_id: "p1",
			wave_id: "wave-001",
			wave_status: "OPEN" as const,
			sources_fingerprint: "fp",
			is_stale: false,
			stale_reasons: [],
			elapsed_ms: 1,
		});
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			requestedUrls.push(url);
			if (
				url.includes("/vault/entities?") &&
				url.includes("lod_center=hub_001")
			) {
				return new Response(
					JSON.stringify({
						freshness: mkFreshness(),
						page: {
							total: 4,
							limit: 150,
							offset: 0,
							has_more: false,
							facets: {},
						},
						items: lodItems,
						default_lod_center: "hub_001",
						lod_edges: lodEdges,
					}),
				);
			}
			if (url.includes("/vault/entities?")) {
				return new Response(
					JSON.stringify({
						freshness: mkFreshness(),
						page: {
							total: 220,
							limit: 50,
							offset: 0,
							has_more: true,
							facets: {},
						},
						items: [
							{
								entity_name: "bronze_001",
								zone: "Z0",
								dv_role: "bronze",
								col_count: 5,
								deg_in: 1,
								is_pii: false,
								plain_summary: "Bronze 001",
							},
						],
						default_lod_center: "hub_001",
						lod_edges: [],
					}),
				);
			}
			if (url.includes("/vault/entities/")) {
				return new Response(
					JSON.stringify({
						freshness: mkFreshness(),
						summary: {
							entity_name: "bronze_001",
							zone: "Z0",
							dv_role: "bronze",
							col_count: 5,
							deg_in: 1,
							is_pii: false,
							plain_summary: "Bronze 001",
						},
						why_plain_english: "Raw snapshot",
						query_hint_sql: "SELECT 1",
						columns: [],
						neighbor_entities: [],
						dialect: "duckdb",
						scoped_ddl: "CREATE TABLE bronze_001 (id INT);",
						scoped_dml: "",
						scoped_ir_json: {},
					}),
				);
			}
			return new Response(JSON.stringify({}));
		}) as unknown as typeof fetch;

		let selected = null as string | null;
		const m = mount(
			createElement(VaultZoneExplorerTab, {
				projectId: "p1",
				selectedEntity: selected,
				onSelectEntity: (next) => {
					selected = next;
				},
			}),
		);
		await flush();
		// Table mode auto-selected bronze_001 for inspector, but graph must NOT center on bronze_001
		expect(selected).toBe("bronze_001");
		const graphBtn = Array.from(m.container.querySelectorAll("button")).find(
			(b) => b.textContent?.includes("Zone Flow Graph"),
		);
		flushSync(() => graphBtn?.click());
		await flush();

		expect(
			requestedUrls.some(
				(u) => u.includes("lod_center=hub_001") && u.includes("lod_hops=1"),
			),
		).toBe(true);
		expect(requestedUrls.some((u) => u.includes("lod_center=bronze_001"))).toBe(
			false,
		);
		expect(m.container.textContent).toContain("Center: hub_001");
		expect(m.container.textContent).toContain("3 edges");
		m.unmount();
	});

	test("ColumnAccountabilityPanel renders pagination controls & filters and keeps unpaginated fixtures working", async () => {
		const previewUrls: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = String(input);
			previewUrls.push(url);
			if (url.includes("/ontology/concepts")) {
				return new Response(
					JSON.stringify({
						freshness: {
							project_id: "p1",
							wave_id: "wave-001",
							wave_status: "OPEN",
							sources_fingerprint: "fp",
							is_stale: false,
							stale_reasons: [],
							elapsed_ms: 1,
						},
						page: {
							total: 0,
							limit: 200,
							offset: 0,
							has_more: false,
							facets: {},
						},
						items: [],
					}),
				);
			}
			if (url.includes("/ontology/accountability")) {
				const isPage2 = url.includes("offset=50");
				return new Response(
					JSON.stringify({
						freshness: {
							project_id: "p1",
							wave_id: "wave-001",
							wave_status: "OPEN",
							sources_fingerprint: "fp",
							is_stale: false,
							stale_reasons: [],
							elapsed_ms: 1,
						},
						commit_allowed: false,
						total_columns: 60,
						mapped_count: 58,
						confirmed_exclusion_count: 0,
						staged_unaccepted_count: 0,
						needs_confirmation_count: 0,
						suggested_exclusion_count: 0,
						unmapped_count: 2,
						page: {
							total: 60,
							limit: 50,
							offset: isPage2 ? 50 : 0,
							has_more: !isPage2,
							facets: {},
						},
						entries: [
							{
								source_id: "s1",
								table_id: "tbl_a",
								col_name: isPage2 ? "col_page2" : "col_page1",
								state: "UNMAPPED",
								sql_type: "VARCHAR",
								logical_type: "UTF8_STRING",
								nullable: true,
								is_pii: false,
							},
						],
					}),
				);
			}
			return new Response(JSON.stringify({}));
		}) as unknown as typeof fetch;

		useProjectStore.setState({ accountabilityDrawerOpen: true });
		const m = mount(
			createElement(ColumnAccountabilityPanel, { projectId: "p1" }),
		);
		await flush();
		expect(m.container.textContent).toContain("col_page1");
		expect(m.container.textContent).toContain("/ 60");

		const nextBtn = Array.from(m.container.querySelectorAll("button")).find(
			(b) => b.textContent === "Next",
		);
		expect(nextBtn?.hasAttribute("disabled")).toBe(false);
		flushSync(() => nextBtn?.click());
		await flush();
		expect(previewUrls.some((u) => u.includes("offset=50"))).toBe(true);
		expect(m.container.textContent).toContain("col_page2");
		m.unmount();
	});

	test("LiveModelingProgressPanel renders DeltaSynthesisPlan & droppedDecisionIds, and VaultScorecardTab renders ProofScopeEnum + CQ coverage badges", async () => {
		useProjectStore.setState({
			activeStep6Run: {
				run_id: "run-6",
				project_id: "p1",
				step: "step6",
				status: "RUNNING",
				policy: "balanced",
				phase: "synthesis",
				attempt: 1,
				budget_turns_used: 2,
				budget_tokens_used: 1500,
				elapsed_seconds: 1,
				last_seq: 1,
			},
			modelingProgress: {
				runId: "run-6",
				activePhase: "synthesis",
				lastStageId: "S6-02",
				lastStageLabel: "Delta overlay",
				lastStatus: null,
				attempt: 1,
				energyE: 0,
				maxAttempts: 4,
				decisionOverflowDropped: 2,
				droppedDecisionIds: ["dec-1", "dec-2"],
				deltaSynthesisPlan: {
					dirty_table_ids: ["tbl_new"],
					dirty_entity_names: ["sat_new"],
					carried_forward_entity_names: ["hub_a", "sat_a", "lnk_ab"],
					invalidated_z3_names: ["pit_a"],
					full_rebuild: false,
				},
			},
		});
		const mProg = mount(createElement(LiveModelingProgressPanel));
		await flush(2);
		expect(mProg.container.textContent).toContain("Delta Reused: 3 entities");
		expect(mProg.container.textContent).toContain(
			"Re-synthesized: 1 tables / 1 entities",
		);
		expect(mProg.container.textContent).toContain("Invalidated Z3: 1");
		expect(mProg.container.textContent).toContain("dec-1, dec-2");
		mProg.unmount();

		globalThis.fetch = (async () =>
			new Response(
				JSON.stringify({
					freshness: {
						project_id: "p1",
						wave_id: "wave-001",
						wave_status: "OPEN",
						sources_fingerprint: "fp",
						is_stale: false,
						stale_reasons: [],
						elapsed_ms: 1,
					},
					page: { total: 1, limit: 50, offset: 0, has_more: false, facets: {} },
					checks: [],
					summary_counts: { PASS: 15 },
					proof_scope: "ESTATE_WAREHOUSE_PUSHDOWN",
					proved_cq_count: 4,
					carried_forward_cq_count: 2,
					deferred_estate_cq_count: 1,
					cq_coverage_counts: {
						PASSED: 4,
						CARRIED_FORWARD_CLEAN: 2,
						DEFERRED_TO_ESTATE_SQL_PACK: 1,
					},
				}),
			)) as unknown as typeof fetch;

		const mScore = mount(createElement(VaultScorecardTab, { projectId: "p1" }));
		await flush();
		expect(mScore.container.textContent).toContain(
			"Proof Scope: ESTATE_WAREHOUSE_PUSHDOWN",
		);
		expect(mScore.container.textContent).toContain("CQ Proved: 4");
		expect(mScore.container.textContent).toContain("CQ Carried Forward: 2");
		expect(mScore.container.textContent).toContain("CQ Deferred Estate: 1");
		mScore.unmount();
	});
});

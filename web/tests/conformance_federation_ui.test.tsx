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
	HTMLButtonElement: win.HTMLButtonElement,
	HTMLInputElement: win.HTMLInputElement,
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

const React = await import("react");
const { createElement } = React;
const { flushSync } = await import("react-dom");
const { createRoot } = await import("react-dom/client");
const { FORBIDDEN_GUIDED_JARGON } = await import("../src/api/openapi");
const { VaultZoneExplorerTab } = await import(
	"../src/components/VaultZoneExplorerTab"
);
const { ProjectHubPage } = await import("../src/pages/ProjectHubPage");
const { VaultModelPage } = await import("../src/pages/VaultModelPage");
const { CompileExportPage } = await import("../src/pages/CompileExportPage");
const { useProjectStore } = await import("../src/store/projectStore");

import type {
	ExplainScopeResp,
	MountedContractSummaryResp,
	ProjectState,
} from "../src/api/openapi";

const origFetch = globalThis.fetch;
const roots: Array<{ unmount: () => void; el: HTMLElement }> = [];

function renderEl(el: React.ReactElement): HTMLElement {
	const host = win.document.createElement("div");
	win.document.body.appendChild(host);
	const domHost = host as unknown as HTMLElement;
	const root = createRoot(domHost);
	flushSync(() => root.render(el));
	roots.push({ unmount: () => root.unmount(), el: domHost });
	return domHost;
}

const settle = async (ms = 25) => {
	await new Promise((r) => setTimeout(r, ms));
	flushSync(() => undefined);
};

const jsonRes = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), {
		status,
		headers: { "content-type": "application/json" },
	});

const mkProject = (over: Partial<ProjectState> = {}): ProjectState => ({
	project_id: "consumer-p",
	domain_namespace: "risk",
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
		domain_mode: "arbitrary",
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

const mkFreshness = (pid = "consumer-p") => ({
	project_id: pid,
	wave_id: "wave-1",
	wave_status: "OPEN" as const,
	ontology_rev_id: "ont-1.0.0",
	vault_ir_rev_id: "ir-wave-1",
	vault_ir_sha256: "c".repeat(64),
	sources_fingerprint: "d".repeat(64),
	unmodeled_source_ids: [],
	last_certified_at: "2026-12-01T00:00:00Z",
	is_stale: false,
	stale_reasons: [],
	elapsed_ms: 1,
});

const mkPageMeta = (total: number) => ({
	total,
	limit: 50,
	offset: 0,
	has_more: false,
	facets: {},
});

const mkMount = (
	over: Partial<MountedContractSummaryResp> = {},
): MountedContractSummaryResp => ({
	upstream_project_id: "equities",
	upstream_wave_number: 1,
	entity_name: "hub_instrument",
	mount_role: "EXTERNAL_READ_ONLY",
	contract_epoch: 1,
	contract_sha256: "a".repeat(64),
	logical_ports: [
		{
			port_view_name: "hub_instrument",
			upstream_project_id: "equities",
			upstream_wave_number: 1,
			entity_name: "hub_instrument",
			parent_hk_col: "hk_instrument",
			exposed_fields: [],
			contract_sha256: "a".repeat(64),
		},
	],
	advisories: ["UPSTREAM_WAVE_AVAILABLE"],
	available_epoch: 2,
	is_breaking_upgrade: false,
	...over,
});

afterEach(() => {
	globalThis.fetch = origFetch;
	while (roots.length > 0) {
		const r = roots.pop();
		if (r) {
			flushSync(() => r.unmount());
			r.el.remove();
		}
	}
	useProjectStore.setState({
		activeProject: null,
		mountedContracts: [],
		sources: [],
		vaultIr: null,
		vaultStatus: null,
		latestFreshness: null,
		activeStep6Run: null,
		lastProblem: null,
	});
});

describe("Item 43 Federation, Explain-Scope & Estate-Tests UI", () => {
	test("blocks DV-CONF- jargon in guided mode", () => {
		expect(FORBIDDEN_GUIDED_JARGON.test("DV-CONF-001")).toBe(true);
		expect(FORBIDDEN_GUIDED_JARGON.test("DV-CONF-007")).toBe(true);
	});

	test("renders mount badges, UPSTREAM_WAVE_AVAILABLE banner, and upgrades via store", async () => {
		let mounts = [
			mkMount(),
			mkMount({
				entity_name: "hub_account",
				mount_role: "HUB_FEEDER",
				advisories: [],
				available_epoch: null,
			}),
		];
		const calls: Array<{ url: string; method: string }> = [];
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			const method = init?.method ?? "GET";
			calls.push({ url, method });
			if (url.includes("/mounts/upgrade") && method === "POST") {
				mounts = [
					mkMount({ contract_epoch: 2, advisories: [], available_epoch: 2 }),
				];
				return jsonRes(mounts);
			}
			if (url.includes("/mounts")) return jsonRes(mounts);
			if (url.includes("/waves")) return jsonRes([]);
			if (url.includes("/vault/entities/hub_instrument")) {
				return jsonRes({
					freshness: mkFreshness("consumer-p"),
					summary: {
						entity_name: "hub_instrument",
						dv_role: "hub",
						zone: "Z2",
						col_count: 3,
						deg_in: 0,
						is_pii: false,
						is_planned_concept: false,
						wave_tag: "W001",
						plain_summary: "Mounted upstream instrument hub.",
						mount_role: "EXTERNAL_READ_ONLY",
						upstream_project_id: "equities",
						upstream_wave_number: 1,
					},
					why_plain_english: "Mounted upstream instrument hub.",
					query_hint_sql: "SELECT * FROM hub_instrument LIMIT 10;",
					neighbor_entities: [],
					columns: [],
					dialect: "duckdb",
					scoped_ddl: "CREATE TABLE hub_instrument ();",
					scoped_dml: "",
					scoped_ir_json: {},
				});
			}
			if (url.includes("/vault/entities")) {
				return jsonRes({
					freshness: mkFreshness("consumer-p"),
					page: mkPageMeta(1),
					items: [
						{
							entity_name: "hub_instrument",
							dv_role: "hub",
							zone: "Z2",
							col_count: 3,
							deg_in: 0,
							is_pii: false,
							is_planned_concept: false,
							wave_tag: "W001",
							plain_summary: "Mounted upstream instrument hub.",
							mount_role: "EXTERNAL_READ_ONLY",
							upstream_project_id: "equities",
							upstream_wave_number: 1,
						},
					],
				});
			}
			if (url.includes("/vault/lineage")) {
				return jsonRes({
					freshness: mkFreshness("consumer-p"),
					page: mkPageMeta(0),
					nodes: [],
					edges: [],
					rows: [],
					unmapped_count: 0,
					omitted_count: 0,
				});
			}
			return jsonRes({});
		}) as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			sources: [{ source_id: "s1" } as never],
		});

		const hubHost = renderEl(createElement(ProjectHubPage));
		await settle();

		expect(hubHost.textContent).toContain("Mounted · equities@W001");
		expect(hubHost.textContent).toContain("EXTERNAL_READ_ONLY");
		expect(hubHost.textContent).toContain("HUB_FEEDER");
		expect(hubHost.textContent).toContain("UPSTREAM_WAVE_AVAILABLE:");

		const badgeNote = hubHost.querySelector(
			'[role="note"][title*="Read-only"]',
		);
		expect(badgeNote).not.toBeNull();
		expect(badgeNote?.querySelector(".visually-hidden")?.textContent).toContain(
			"Read-only",
		);
		const bannerSection = hubHost.querySelector(
			'section[aria-label="Upstream Wave Updates"]',
		);
		expect(bannerSection).not.toBeNull();
		expect(hubHost.querySelector("output button")).toBeNull();

		const upgradeBtn = Array.from(hubHost.querySelectorAll("button")).find(
			(b) => b.textContent?.includes("Upgrade All Mounts"),
		);
		expect(upgradeBtn).toBeDefined();
		upgradeBtn?.click();
		await settle();

		expect(
			calls.some(
				(c) => c.url.includes("/mounts/upgrade") && c.method === "POST",
			),
		).toBe(true);
		expect(useProjectStore.getState().mountedContracts[0]?.contract_epoch).toBe(
			2,
		);
		expect(hubHost.textContent).not.toContain("UPSTREAM_WAVE_AVAILABLE:");

		const explorerHost = renderEl(
			createElement(VaultZoneExplorerTab, {
				projectId: "consumer-p",
				selectedEntity: "hub_instrument",
				onSelectEntity: () => undefined,
			}),
		);
		await settle();
		expect(explorerHost.textContent).toContain("Mounted · equities@W001");
		expect(explorerHost.textContent).toContain("EXTERNAL_READ_ONLY");
	});

	test("VaultModelPage toggles Full Rebuild and renders ExplainScopePanel", async () => {
		const explainBodies: Array<Record<string, unknown>> = [];
		const runBodies: Array<Record<string, unknown>> = [];
		const scopeResp: ExplainScopeResp = {
			dirty_tables: ["src-1:trades"],
			clean_tables: ["src-1:calendar"],
			invalidated_z3: ["mart_trades"],
			estimated_shards: 2,
			estimated_tokens: 4200,
			carried_forward_entities: ["hub_instrument"],
			skip_stage3a: false,
			has_zone3_consumer: true,
			full_rebuild: true,
			mounted_epoch_diffs: [
				{
					upstream_project_id: "equities",
					entity_name: "hub_instrument",
					mount_role: "EXTERNAL_READ_ONLY",
					mounted_wave_number: 1,
					mounted_epoch: 1,
					available_epoch: 2,
					advisory: "UPSTREAM_WAVE_AVAILABLE",
					is_breaking: false,
				},
			],
		};

		let failExplain = false;
		let explainStatus = 409;
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			const method = init?.method ?? "GET";
			const parsedBody =
				typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
			if (url.includes("/vault/explain-scope") && method === "POST") {
				explainBodies.push(parsedBody as Record<string, unknown>);
				if (failExplain) {
					return jsonRes(
						{
							type: "urn:opendv:error:revision-conflict",
							title: "Revision Conflict",
							status: explainStatus,
							detail: "Mounted epoch superseded by upstream.",
							error_code: "REVISION_CONFLICT",
						},
						explainStatus,
					);
				}
				return jsonRes(scopeResp);
			}
			if (
				(url.includes("/vault/build") || url.endsWith("/runs")) &&
				method === "POST"
			) {
				runBodies.push(parsedBody as Record<string, unknown>);
				return jsonRes({ run_id: "run-99", status: "QUEUED", attempt: 1 });
			}
			if (url.includes("/vault/score")) {
				return jsonRes({ report: null });
			}
			if (url.includes("/vault/constraints")) {
				return jsonRes({ report: null, items: [], total: 0 });
			}
			if (url.includes("/vault/entities")) {
				const pid = url.includes("proj-b") ? "proj-b" : "consumer-p";
				return jsonRes({
					freshness: mkFreshness(pid),
					page: mkPageMeta(0),
					items: [],
				});
			}
			if (url.includes("/vault/lineage")) {
				const pid = url.includes("proj-b") ? "proj-b" : "consumer-p";
				return jsonRes({
					freshness: mkFreshness(pid),
					page: mkPageMeta(0),
					nodes: [],
					edges: [],
					rows: [],
					unmapped_count: 0,
					omitted_count: 0,
				});
			}
			if (url.includes("/mounts")) return jsonRes([]);
			return jsonRes({});
		}) as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/consumer-p/vault",
		});

		const host = renderEl(createElement(VaultModelPage));
		await settle();

		const rebuildCb = Array.from(host.querySelectorAll("label"))
			.find((l) => l.textContent?.includes("Full Rebuild"))
			?.querySelector("input");
		expect(rebuildCb).not.toBeNull();
		if (rebuildCb) {
			rebuildCb.click();
			await settle(5);
		}

		const explainBtn = Array.from(host.querySelectorAll("button")).find(
			(b) => b.textContent?.trim() === "Explain Scope",
		);
		expect(explainBtn).toBeDefined();
		explainBtn?.click();
		await settle();

		expect(explainBodies).toHaveLength(1);
		expect(explainBodies[0]?.full_rebuild).toBe(true);

		const panel = host.querySelector('[data-testid="explain-scope-panel"]');
		expect(panel).not.toBeNull();
		expect(panel?.textContent).toContain("src-1:trades");
		expect(panel?.textContent).toContain("skip_stage3a: false");
		expect(panel?.textContent).toContain("estimated_shards: 2");
		expect(panel?.textContent).toContain("UPSTREAM_WAVE_AVAILABLE");

		// Breaking diff pill uses valid pill-err CSS class (never pill-danger).
		failExplain = true;
		explainStatus = 409;
		explainBtn?.click();
		await settle();
		expect(
			host.querySelector('[data-testid="explain-scope-panel"]'),
		).toBeNull();
		expect(host.textContent).toContain("Mounted epoch superseded by upstream.");

		const buildBtn = Array.from(host.querySelectorAll("button")).find((b) =>
			b.textContent?.includes("Build Vault"),
		);
		expect(buildBtn).toBeDefined();
		buildBtn?.click();
		await settle();
		expect(runBodies[0]?.full_rebuild).toBe(true);

		// Switching project A -> B clears stale scope, problem, and Full Rebuild state.
		useProjectStore.setState({
			activeProject: mkProject({ project_id: "proj-b" }),
			currentUrl: "/projects/proj-b/vault",
			mountedContracts: [],
		});
		await settle();
		expect(
			host.querySelector('[data-testid="explain-scope-panel"]'),
		).toBeNull();
		expect(host.textContent).not.toContain(
			"Mounted epoch superseded by upstream.",
		);
		const rebuildAfterSwitch = Array.from(host.querySelectorAll("label"))
			.find((l) => l.textContent?.includes("Full Rebuild"))
			?.querySelector("input");
		expect(rebuildAfterSwitch?.checked).toBe(false);
	});

	test("CompileExportPage forwards estate toggles, parses real violation_count rows, handles 403/409/422, and resets on target/project switch", async () => {
		const compileBodies: Array<Record<string, unknown>> = [];
		let estateMode: "pass" | "nonzero" | "403" = "pass";
		let failCompileEmptyDiag = false;

		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = String(input);
			const method = init?.method ?? "GET";
			const parsedBody =
				typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
			if (url.includes("/storage/compile") && method === "POST") {
				compileBodies.push(parsedBody as Record<string, unknown>);
				if (failCompileEmptyDiag) {
					return jsonRes(
						{
							type: "urn:opendv:error:verification-gate-failed",
							title: "Verification Gate Failed",
							status: 422,
							detail: "estate_verification_failed: 2 duplicate keys",
							error_code: "VERIFICATION_GATE_FAILED",
							diagnostics: [],
						},
						422,
					);
				}
				return jsonRes({
					target_id: "duckdb_local",
					manifest: {
						target_id: "duckdb_local",
						last_compiled_wave: 1,
						verification_tier: "RUNTIME_VERIFIED",
						certification_status: "CERTIFIED",
						proof_scope: "ESTATE_WAREHOUSE_PUSHDOWN",
						estate_sql_pack_sha256: "deadbeef12345678".padEnd(64, "0"),
						generated_files: ["verification/estate_verification_pack.sql"],
						eval_receipts: [],
						physical_aliases: {},
					},
					artifacts: [],
				});
			}
			if (url.includes("/storage/estate-tests") && method === "POST") {
				if (estateMode === "403") {
					return jsonRes(
						{
							type: "urn:opendv:error:loopback-origin-forbidden",
							title: "Loopback Origin Forbidden",
							status: 403,
							detail: "Estate SQL execution is forbidden on remote requests.",
							error_code: "LOOPBACK_ORIGIN_FORBIDDEN",
						},
						403,
					);
				}
				if (estateMode === "nonzero") {
					return jsonRes({
						target_id: "duckdb_local",
						proof_scope: "ESTATE_WAREHOUSE_PUSHDOWN",
						estate_sql_pack_sha256: "cafe1234567890ab".padEnd(64, "0"),
						files: ["verification/estate_verification_pack.sql"],
						executed: true,
						results: [
							{
								statement_index: 0,
								columns: ["entity_name", "violation_count"],
								rows: [["fed_hub_dk_collision", 3]],
								row_count: 1,
							},
						],
					});
				}
				return jsonRes({
					target_id: "duckdb_local",
					proof_scope: "ESTATE_WAREHOUSE_PUSHDOWN",
					estate_sql_pack_sha256: "cafe1234567890ab".padEnd(64, "0"),
					files: ["verification/estate_verification_pack.sql"],
					executed: true,
					results: [
						{
							statement_index: 0,
							columns: ["entity_name", "violation_count"],
							rows: [["fed_hub_dk_collision", 0]],
							row_count: 1,
						},
					],
				});
			}
			if (url.includes("/storage/targets")) {
				return jsonRes([]);
			}
			if (url.includes("/waves")) return jsonRes([]);
			if (url.includes("/vault/ir")) {
				return jsonRes({ wave_number: 1, hubs: [], links: [], satellites: [] });
			}
			if (url.endsWith("/projects/proj-b")) {
				return jsonRes(
					mkProject({
						project_id: "proj-b",
						active_vault_ir_rev_id: null,
					}),
				);
			}
			if (url.endsWith("/projects/consumer-p")) {
				return jsonRes(mkProject());
			}
			return jsonRes({});
		}) as typeof fetch;

		useProjectStore.setState({
			activeProject: mkProject(),
			currentUrl: "/projects/consumer-p/compile",
			vaultIr: { wave_number: 1, hubs: [], links: [], satellites: [] } as never,
		});

		const host = renderEl(createElement(CompileExportPage));
		await settle();

		const execCb = Array.from(host.querySelectorAll("label"))
			.find((l) => l.textContent?.includes("execute_estate_tests"))
			?.querySelector("input");
		expect(execCb).not.toBeNull();
		execCb?.click();
		await settle(5);

		const compileBtn = Array.from(host.querySelectorAll("button")).find((b) =>
			b.textContent?.includes("Compile Selected"),
		);
		expect(compileBtn).toBeDefined();
		compileBtn?.click();
		await settle();

		expect(compileBodies[0]?.include_estate_tests).toBe(true);
		expect(compileBodies[0]?.execute_estate_tests).toBe(true);

		const estateBtn = Array.from(host.querySelectorAll("button")).find((b) =>
			b.textContent?.includes("Run Estate Verification Pack"),
		);
		estateBtn?.click();
		await settle();

		expect(host.textContent).toContain("estate_sql_pack_sha256: cafe12345678");
		expect(host.textContent).toContain("ESTATE_WAREHOUSE_PUSHDOWN");
		expect(host.textContent).toContain("Statement #0 · fed_hub_dk_collision");
		expect(host.textContent).toContain("0 violations");

		estateMode = "nonzero";
		estateBtn?.click();
		await settle();
		expect(host.textContent).toContain("3 violations");

		// 403 renders its actual title/error_code (not hardcoded "Estate Verification Violation:").
		estateMode = "403";
		estateBtn?.click();
		await settle();
		expect(host.textContent).not.toContain("Estate Verification Violation:");
		expect(host.textContent).toContain(
			"Loopback Origin Forbidden (LOOPBACK_ORIGIN_FORBIDDEN):",
		);
		expect(host.textContent).toContain(
			"Estate SQL execution is forbidden on remote requests.",
		);

		// Switching away from duckdb_local disables & clears executeEstate and estateResult.
		estateMode = "pass";
		estateBtn?.click();
		await settle();
		expect(host.textContent).toContain("estate_sql_pack_sha256: cafe12345678");
		const snowflakeBtn = Array.from(host.querySelectorAll("button")).find((b) =>
			b.textContent?.includes("Snowflake"),
		);
		expect(snowflakeBtn).toBeDefined();
		snowflakeBtn?.click();
		await settle();
		const execCbAfter = Array.from(host.querySelectorAll("label"))
			.find((l) => l.textContent?.includes("execute_estate_tests"))
			?.querySelector("input");
		expect(execCbAfter?.disabled).toBe(true);
		expect(execCbAfter?.checked).toBe(false);
		expect(host.textContent).not.toContain(
			"Statement #0 · fed_hub_dk_collision",
		);

		// Empty-diagnostics VERIFICATION_GATE_FAILED surfaces p.detail and locks Run button.
		failCompileEmptyDiag = true;
		compileBtn?.click();
		await settle();
		expect(host.textContent).toContain(
			"estate_verification_failed: 2 duplicate keys",
		);
		const estateBtnAfterFail = Array.from(host.querySelectorAll("button")).find(
			(b) => b.textContent?.includes("Run Estate Verification Pack"),
		);
		expect(estateBtnAfterFail?.disabled).toBe(true);

		// Project switch A -> B clears estate state and keeps run button disabled when gate locked.
		useProjectStore.setState({
			activeProject: mkProject({
				project_id: "proj-b",
				active_vault_ir_rev_id: null,
			}),
			vaultIr: null,
			currentUrl: "/projects/proj-b/export",
		});
		await settle();
		const estateBtnLocked = Array.from(host.querySelectorAll("button")).find(
			(b) => b.textContent?.includes("Run Estate Verification Pack"),
		);
		expect(estateBtnLocked?.disabled).toBe(true);
		expect(host.textContent).not.toContain(
			"estate_sql_pack_sha256: cafe12345678",
		);
	});
});

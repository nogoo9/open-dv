import { afterEach, describe, expect, test } from "bun:test";
import { Window } from "happy-dom";

const win = new Window({ url: "http://127.0.0.1:8420/" });
const g = globalThis as unknown as Record<string, unknown>;
for (const k of [
	"window",
	"document",
	"navigator",
	"location",
	"history",
	"HTMLElement",
	"HTMLDialogElement",
	"HTMLInputElement",
	"HTMLTextAreaElement",
	"HTMLSelectElement",
	"HTMLButtonElement",
	"HTMLFormElement",
	"Element",
	"Node",
	"Event",
	"KeyboardEvent",
	"MouseEvent",
	"FormData",
	"File",
	"Blob",
]) {
	g[k] = (win as unknown as Record<string, unknown>)[k];
}
g.IS_REACT_ACT_ENVIRONMENT = true;

let copiedText = "";
Object.defineProperty(win.navigator, "clipboard", {
	configurable: true,
	value: {
		writeText: async (text: string) => {
			copiedText = text;
		},
	},
});

const dlgProto = win.HTMLDialogElement.prototype as unknown as {
	showModal?: () => void;
	close?: () => void;
};
dlgProto.showModal = function showModal(this: {
	open: boolean;
	setAttribute: (k: string, v: string) => void;
}) {
	this.open = true;
	this.setAttribute("open", "");
};
dlgProto.close = function close(this: {
	open: boolean;
	removeAttribute: (k: string) => void;
}) {
	this.open = false;
	this.removeAttribute("open");
};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const {
	FORBIDDEN_GUIDED_JARGON,
	MAX_UPLOAD_BYTES,
	UPLOAD_EXT_TO_KIND,
	inferUploadKind,
} = await import("../src/api/openapi");
const { createInitialDirtyFlags, useProjectStore } = await import(
	"../src/store/projectStore"
);
const { ProjectsLandingPage } = await import(
	"../src/pages/ProjectsLandingPage"
);
const { SetupDataPage } = await import("../src/pages/SetupDataPage");
const { BusinessConceptsPage } = await import(
	"../src/pages/BusinessConceptsPage"
);
const { EvidencePreviewPane, normalizeAlgA9bText } = await import(
	"../src/components/EvidencePreviewPane"
);
const { AskFiboDrawer } = await import("../src/components/AskFiboDrawer");
const { Step3bScanView } = await import("../src/components/Step3bScanView");
const { AgentIoDrawer } = await import("../src/components/AgentIoDrawer");

const origFetch = globalThis.fetch;
let roots: ReturnType<typeof createRoot>[] = [];

const PROJ_SNAP = {
	cegar_policy: "balanced" as const,
	dbt_sql_dialect: "duckdb" as const,
	discovery_mode: "incremental_new" as const,
	domain_mode: "fibo" as const,
	harness_provider: "agy" as const,
	proving_sample_rows: 200,
	real_row_proving: true,
	secret_precedence: "store_first" as const,
	v7_critic_tier: "FRONTIER_CRITIC" as const,
	auto_approve_ocr: false,
};

const WORKSPACE_SETTINGS = {
	...PROJ_SNAP,
	schema_version: "2.0" as const,
	secret_backend: "keyring" as const,
	stage1_max_concurrency: 2,
	updated_at: "2026-01-01T00:00:00Z",
	connection_profiles: {
		prod_uc: {
			adapter_id: "databricks_uc",
			display_name: "Prod UC",
			uri_or_path: "uc://prod.gold",
			profile_timeout_seconds: 30,
			options: {
				host: "https://saved.cloud",
				http_path: "/sql/2",
				catalog: "prod",
				schema: "gold",
			},
			secret_refs: ["SAVED_REF"],
		},
	},
};

const jsonResp = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});

const problemResp = (
	status: number,
	error_code: string,
	title: string,
	detail: string,
) =>
	jsonResp(
		{
			type: `https://opendv.local/errors/${error_code}`,
			title,
			status,
			detail,
			error_code,
			retryable: false,
			request_id: "req-1",
		},
		status,
	);

const tick = () => new Promise<void>((r) => setTimeout(r, 15));

function mount(el: React.ReactElement): HTMLElement {
	const host = win.document.createElement("div") as unknown as HTMLElement;
	win.document.body.appendChild(
		host as unknown as Parameters<typeof win.document.body.appendChild>[0],
	);
	const root = createRoot(host);
	roots.push(root);
	act(() => {
		root.render(el);
	});
	return host;
}

const settle = () => act(async () => void (await tick()));

const click = (el: Element) =>
	act(async () => {
		el.dispatchEvent(
			new win.MouseEvent("click", { bubbles: true }) as unknown as Event,
		);
		await tick();
	});

const setValue = (el: Element, value: string) => {
	const proto =
		el.tagName === "TEXTAREA"
			? win.HTMLTextAreaElement.prototype
			: el.tagName === "SELECT"
				? win.HTMLSelectElement.prototype
				: win.HTMLInputElement.prototype;
	const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
	return act(async () => {
		setter?.call(el, value);
		el.dispatchEvent(
			new win.Event("input", { bubbles: true }) as unknown as Event,
		);
		el.dispatchEvent(
			new win.Event("change", { bubbles: true }) as unknown as Event,
		);
		await tick();
	});
};

const submitForm = (form: Element) =>
	act(async () => {
		form.dispatchEvent(
			new win.Event("submit", {
				bubbles: true,
				cancelable: true,
			}) as unknown as Event,
		);
		await tick();
	});

const btn = (
	root: Pick<Element, "querySelectorAll">,
	text: string,
	exact = false,
) =>
	[...root.querySelectorAll("button")].find((b) =>
		exact ? b.textContent?.trim() === text : b.textContent?.includes(text),
	) as unknown as HTMLButtonElement | undefined;

afterEach(() => {
	useProjectStore.getState().abortRunSse();
	for (const r of roots) act(() => r.unmount());
	roots = [];
	win.document.body.innerHTML = "";
	globalThis.fetch = origFetch;
	copiedText = "";
	useProjectStore.setState({
		currentUrl: "/",
		activeProject: null,
		projectsSummary: [],
		sources: [],
		documentMaps: [],
		ontologyBundle: null,
		vaultIr: null,
		failedVerifyWaveId: null,
		missingSecretRefs: [],
		settings: null,
		readiness: null,
		step3ScanDraft: {},
		hiddenProposalIds: [],
		dirtyFlags: createInitialDirtyFlags(),
		activeStep4Run: null,
		activeStep6Run: null,
		sseEvents: [],
		lastReceivedSeq: 0,
		sseDisconnected: false,
		sseActiveRunId: null,
		exportImportOpen: false,
		exportImportFile: null,
		lastProblem: null,
	});
});

describe("Landing & Stage 1 · Project Init, Domain Mode, Sources & Recovery", () => {
	test("ProjectsLandingPage validates project_id/domain, imports bundle, and confirms delete via native dialog", async () => {
		const calls: string[] = [];
		const projA = {
			project_id: "am-ibor-2026",
			domain_namespace: "asset_management",
			active_ontology_rev_id: null,
			open_wave_id: null,
			latest_sealed_wave_id: null,
			active_vault_ir_rev_id: null,
			has_active_lease: true,
			source_count: 1,
			table_count: 2,
			created_at: "2026-01-01T00:00:00Z",
			updated_at: "2026-01-02T00:00:00Z",
			settings_snapshot: PROJ_SNAP,
		};
		const projB = {
			...projA,
			project_id: "retail-core",
			has_active_lease: false,
			updated_at: "2026-01-01T00:00:00Z",
		};
		const cap: { init: Record<string, unknown> | null } = { init: null };

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.endsWith("/api/v1/starter-packs")) {
				return jsonResp([
					{
						pack_id: "am_core_spine",
						title: "AM Core Spine",
						domain_namespace: "asset_management",
						hub_count: 3,
					},
				]);
			}
			if (url.endsWith("/api/v1/projects") && init?.method === "POST") {
				cap.init = JSON.parse(String(init.body));
				return jsonResp(projB);
			}
			if (url.endsWith("/api/v1/projects")) return jsonResp([projB]);
			if (
				url.endsWith("/api/v1/projects/retail-core") &&
				init?.method === "DELETE"
			) {
				return jsonResp({ deleted: true });
			}
			return jsonResp({});
		}) as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/",
			activeProject: projA,
			projectsSummary: [
				{
					project_id: projA.project_id,
					domain_namespace: projA.domain_namespace,
					updated_at: projA.updated_at,
				},
				{
					project_id: projB.project_id,
					domain_namespace: projB.domain_namespace,
					updated_at: projB.updated_at,
				},
			],
		});

		const host = mount(React.createElement(ProjectsLandingPage));
		await settle();

		expect(calls.some((c) => c === "GET /api/v1/projects/am-ibor-2026")).toBe(
			false,
		);

		await click(btn(host, "+ New Project") as unknown as Element);
		const dlg = host.querySelector("dialog[open]") as Element;
		const idInput = dlg.querySelector(
			'input[placeholder="am-ibor-2026"]',
		) as Element;
		const nsInput = dlg.querySelector(
			'input[placeholder="finance"]',
		) as Element;
		const form = dlg.querySelector("form") as Element;

		for (const badId of ["import", "con", "Bad Space"]) {
			await setValue(idInput, badId);
			await submitForm(form);
			expect(calls.some((c) => c === "POST /api/v1/projects")).toBe(false);
		}
		await setValue(idInput, "valid-proj-1");
		await setValue(nsInput, "Invalid NS!");
		await submitForm(form);
		expect(calls.some((c) => c === "POST /api/v1/projects")).toBe(false);
		await setValue(nsInput, "asset_management");
		await submitForm(form);
		expect(cap.init).toMatchObject({
			project_id: "valid-proj-1",
			domain_namespace: "asset_management",
			baseline_format: "yaml",
		});

		await click(btn(host, "Import .opendv.zip") as unknown as Element);
		expect(useProjectStore.getState().exportImportOpen).toBe(true);

		const delBtn = btn(host, "Delete", true);
		expect(delBtn).toBeTruthy();
		await click(delBtn as unknown as Element);
		await click(btn(host, "Confirm Delete") as unknown as Element);
		expect(calls.some((c) => c.startsWith("DELETE /api/v1/projects/"))).toBe(
			true,
		);
	});

	test("SetupDataPage enforces upload helpers, zero mount probes, LOCK-wave-N & recovery dialogs", async () => {
		const calls: string[] = [];
		const srcLocked = {
			source_id: "src-locked",
			kind: "sqlite",
			uri_or_filename: "data/am.sqlite",
			status: "METADATA_ONLY_BINARY_ABSENT" as const,
			table_count: 1,
			page_count: 0,
			locked_in_wave: "wave-1",
			attached_at: "2026-01-01T00:00:00Z",
			connector_config: {
				adapter_id: "sqlite",
				display_name: "SQLite",
				options: { uri: "data/am.sqlite" },
				secret_refs: [],
			},
		};
		const srcDb = {
			source_id: "src-uc",
			kind: "databricks_uc",
			uri_or_filename: "uc://cat.sch",
			status: "NEEDS_LOCAL_SECRET_BINDING" as const,
			table_count: 0,
			page_count: 0,
			locked_in_wave: null,
			attached_at: "2026-01-01T00:00:00Z",
			connector_config: {
				adapter_id: "databricks_uc",
				display_name: "Databricks Unity Catalog",
				options: {
					host: "https://db.cloud",
					http_path: "/sql/1",
					catalog: "main",
					schema: "core",
				},
				secret_refs: ["DBX_PAT"],
			},
		};
		const cap: {
			patches: Record<string, unknown>[];
			sec: Record<string, unknown> | null;
		} = { patches: [], sec: null };

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.endsWith("/sources") && init?.method === "POST") {
				return jsonResp(srcLocked);
			}
			if (url.endsWith("/sources")) return jsonResp([srcLocked, srcDb]);
			if (url.endsWith("/evidence/documents/map")) return jsonResp([]);
			if (url.endsWith("/stage1/jobs")) {
				return jsonResp({
					project_id: "p2",
					max_concurrency: 2,
					workspace_active_count: 0,
					queued_count: 0,
					running_count: 0,
					failed_count: 0,
					jobs: [],
					latest_seq: 0,
				});
			}
			if (url.includes("/evidence/catalog")) {
				return jsonResp({
					items: [
						{
							entry_id: "t1",
							entry_kind: "table",
							source_id: "src-locked",
							source_name: "am.sqlite",
							source_kind: "sqlite",
							title: "positions",
							cluster_id: "c1",
							col_count: 2,
							pii_col_count: 0,
							badge: "NEW",
						},
					],
					counts: { total_tables: 1, total_docs: 0, needs_ocr_docs: 0 },
					page: { limit: 50, offset: 0, total: 1, has_more: false },
				});
			}
			if (url.includes("/evidence/tables/index")) {
				return jsonResp({
					items: [
						{
							table_id: "t1",
							source_id: "src-locked",
							table_name: "positions",
							cluster_id: "c1",
							col_count: 2,
							pii_col_count: 0,
							badge: "NEW",
						},
					],
					page: { limit: 50, offset: 0, total: 1, has_more: false },
				});
			}
			if (url.includes("/evidence/tables/t1")) {
				return jsonResp({
					table_id: "t1",
					source_id: "src-locked",
					columns: ["id", "acct"],
					rows: [["1", "A-100"]],
					total_rows: 1,
				});
			}
			if (url.endsWith("/api/v1/secrets") && init?.method === "POST") {
				cap.sec = JSON.parse(String(init.body));
				return jsonResp({
					key: cap.sec?.key,
					backend: "user_state_file",
					present: true,
				});
			}
			if (url.endsWith("/api/v1/secrets")) {
				return jsonResp([
					{ key: "SAVED_TOK", backend: "keyring", present: true },
				]);
			}
			if (url.endsWith("/api/v1/projects/p2") && !init?.method) {
				return jsonResp({
					project_id: "p2",
					domain_namespace: "am",
					has_active_lease: false,
					source_count: 2,
					table_count: 1,
					created_at: "t",
					updated_at: "t",
					settings_snapshot: PROJ_SNAP,
				});
			}
			if (url.endsWith("/sources/attach") && init?.method === "POST") {
				return jsonResp(srcLocked);
			}
			if (url.endsWith("/sources/src-uc") && init?.method === "PATCH") {
				cap.patches.push(JSON.parse(String(init.body)));
				return jsonResp({ ...srcDb, status: "READY_OFFLINE" });
			}
			return jsonResp({});
		}) as typeof fetch;

		expect(Object.keys(UPLOAD_EXT_TO_KIND).length).toBe(13);
		expect(new Set(Object.values(UPLOAD_EXT_TO_KIND)).size).toBe(9);
		expect(inferUploadKind("notes.markdown")).toBe("markdown");
		expect(MAX_UPLOAD_BYTES).toBeGreaterThan(0);

		useProjectStore.setState({
			currentUrl: "/projects/p2/setup",
			settings: WORKSPACE_SETTINGS,
			activeProject: {
				project_id: "p2",
				domain_namespace: "am",
				has_active_lease: false,
				source_count: 2,
				table_count: 1,
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});

		const host = mount(React.createElement(SetupDataPage));
		await settle();

		expect(
			calls.some((c) => c.includes("/ontology") || c.includes("/vault/ir")),
		).toBe(false);
		expect(host.textContent).toContain("A-100");

		await click(btn(host, "Path / Databricks") as unknown as Element);
		const uriInput = host.querySelector(
			'input[aria-label="Workspace path or URI"]',
		) as Element;
		await setValue(uriInput, "data/positions.sqlite");
		const attachForm = uriInput.closest("form") as Element;
		await submitForm(attachForm);
		expect(
			calls.some((c) => c.includes("POST /api/v1/projects/p2/sources")),
		).toBe(true);

		const sourcesTab = btn(host, "Sources (2)");
		expect(sourcesTab).toBeTruthy();
		await click(sourcesTab as unknown as Element);

		const inspectBtns = [...host.querySelectorAll("button")].filter(
			(b) => b.textContent?.trim() === "Inspect",
		);
		expect(inspectBtns.length).toBeGreaterThanOrEqual(2);
		await click(inspectBtns[0] as unknown as Element);
		expect(host.textContent).toContain("LOCK-wave-1");
		expect(btn(host, "Detach")?.disabled).toBe(true);
		await click(btn(host, "Close") as unknown as Element);

		const editBtns = [...host.querySelectorAll("button")].filter(
			(b) => b.textContent?.trim() === "Edit",
		);
		expect(editBtns.length).toBeGreaterThanOrEqual(2);
		await click(editBtns[1] as unknown as Element);
		const dlg = host.querySelector("dialog[open]") as Element;
		await setValue(
			dlg.querySelector("input.input.mono") as Element,
			"uc://prod.gold",
		);
		expect(useProjectStore.getState().dirtyFlags.step2Secret).toBe(true);
	});
});

describe("Stage 1 Catalog Pagination & Document Scan Gate", () => {
	test("handles 400-table paginated index, responsive preview table, and Step3bScanView approval", async () => {
		const calls: string[] = [];
		const cap: { approve: Record<string, unknown> | null } = { approve: null };
		const pageItems = Array.from({ length: 50 }, (_, i) => ({
			table_id: `tbl-${i}`,
			source_id: "src-off",
			table_name: i < 3 ? `shard_000${i + 1}` : `entity_${i}`,
			cluster_id: `cl-${Math.floor(i / 50)}`,
			col_count: 5,
			pii_col_count: i === 0 ? 2 : 0,
			badge: "NEW" as const,
		}));
		const doc1 = {
			doc_id: "doc-1",
			filename: "policy.pdf",
			format: "pdf" as const,
			page_count: 2,
			approved_scan_pages: [1],
			outline: [{ page_start: 1, title: "Overview", level: 1 }],
			pages: [
				{
					page_number: 1,
					char_count: 240,
					has_images: false,
					is_scanned_or_low_density: false,
					ocr_box_count: 0,
					canonical_text_sha256: "deadbeef1234",
					heading_preview: "Intro",
				},
				{
					page_number: 2,
					char_count: 10,
					has_images: true,
					is_scanned_or_low_density: true,
					ocr_box_count: 3,
					canonical_text_sha256: "cafebabe5678",
					heading_preview: "Scan",
				},
			],
		};

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.endsWith("/projects/p3")) {
				return jsonResp({
					project_id: "p3",
					domain_namespace: "am",
					has_active_lease: false,
					source_count: 1,
					table_count: 400,
					created_at: "t",
					updated_at: "t",
					settings_snapshot: PROJ_SNAP,
				});
			}
			if (url.endsWith("/sources")) {
				return jsonResp([
					{
						source_id: "src-off",
						kind: "sqlite",
						uri_or_filename: "off.sqlite",
						status: "METADATA_ONLY_BINARY_ABSENT",
						table_count: 400,
						attached_at: "t",
					},
				]);
			}
			if (url.endsWith("/stage1/jobs")) {
				return jsonResp({
					project_id: "p3",
					max_concurrency: 2,
					workspace_active_count: 0,
					queued_count: 0,
					running_count: 0,
					failed_count: 0,
					jobs: [],
					latest_seq: 0,
				});
			}
			if (url.includes("/evidence/catalog")) {
				const off = url.includes("offset=50") ? 50 : 0;
				return jsonResp({
					items: pageItems.map((it) => ({
						entry_id: off ? `tbl-p2-${it.table_id}` : it.table_id,
						entry_kind: "table",
						source_id: "src-off",
						source_name: "off.sqlite",
						source_kind: "sqlite",
						title: it.table_name,
						cluster_id: it.cluster_id,
						col_count: it.col_count,
						pii_col_count: it.pii_col_count,
						badge: it.badge,
					})),
					counts: { total_tables: 400, total_docs: 0, needs_ocr_docs: 0 },
					page: { limit: 50, offset: off, total: 400, has_more: off === 0 },
				});
			}
			if (url.includes("/evidence/tables/index")) {
				const off = url.includes("offset=50") ? 50 : 0;
				return jsonResp({
					items: pageItems.map((it) => ({
						...it,
						table_id: off ? `tbl-p2-${it.table_id}` : it.table_id,
					})),
					page: { limit: 50, offset: off, total: 400, has_more: off === 0 },
				});
			}
			if (url.includes("/evidence/tables/tbl-0")) {
				return jsonResp({
					table_id: "tbl-0",
					source_id: "src-off",
					columns: ["id", "ssn"],
					rows: [["1", "***"]],
					total_rows: 120,
				});
			}
			if (url.endsWith("/evidence/documents/map")) return jsonResp([doc1]);
			if (url.includes("/evidence/documents/doc-1/pages")) {
				return jsonResp([
					{
						doc_id: "doc-1",
						page_number: 1,
						masked_text: "Approved text p1",
						is_scanned: false,
						scan_approved: true,
					},
				]);
			}
			if (url.endsWith("/stage1/ocr") && init?.method === "POST") {
				cap.approve = JSON.parse(String(init.body));
				return jsonResp({
					job_id: "s1-ocr-1",
					project_id: "p3",
					kind: "ocr_local",
					status: "QUEUED",
					label: "OCR: policy.pdf",
					source_id: "doc-1",
					source_binary_sha256: null,
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "queued",
					waiting_for_workspace_slot: false,
					retryable: true,
					error: null,
					created_at: "2026-01-01T00:00:00Z",
				});
			}
			if (
				url.endsWith("/evidence/documents/doc-1/approve-scan") &&
				init?.method === "POST"
			) {
				cap.approve = JSON.parse(String(init.body));
				return jsonResp({ ...doc1, approved_scan_pages: [1, 2] });
			}
			return jsonResp([]);
		}) as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/p3/setup",
			activeProject: {
				project_id: "p3",
				domain_namespace: "am",
				has_active_lease: false,
				source_count: 1,
				table_count: 400,
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});

		const t0 = performance.now();
		const host = mount(React.createElement(SetupDataPage));
		await settle();
		expect(performance.now() - t0).toBeLessThan(350);

		expect(host.textContent).toContain("400 tables");
		expect(host.textContent).toContain("shard_0001");
		expect(host.querySelector(".table-scroll-region")).not.toBeNull();
		expect(host.querySelector("table.responsive-table")).not.toBeNull();
		await click(btn(host, "Next", true) as unknown as Element);
		expect(calls.some((c) => c.includes("offset=50"))).toBe(true);

		const scanHost = mount(
			React.createElement(Step3bScanView, {
				projectId: "p3",
				docMap: doc1,
				selectedDocId: "doc-1",
				inline: true,
				setProblem: () => {},
			}),
		);
		await settle();
		expect(scanHost.textContent).toContain("Approved ✓");
		expect(scanHost.textContent).toContain("Page 2 · [ocr] ready (3 boxes)");
		await click(
			scanHost.querySelector(
				'form.callout-coral input[type="checkbox"]',
			) as Element,
		);
		await setValue(
			scanHost.querySelector("form.callout-coral textarea") as Element,
			"Verified OCR box mask",
		);
		await submitForm(scanHost.querySelector("form.callout-coral") as Element);
		expect(cap.approve).toEqual({
			source_id: "doc-1",
			page_numbers: [2],
			rationale: "Verified OCR box mask",
		});
	});
});

describe("Stage 2 · Discovery, Holds, EvidencePreviewPane, AskFibo & Remediation", () => {
	test("handles Holds, EvidencePreviewPane Alg A.9b normalization, AskFiboDrawer & FORBIDDEN_GUIDED_JARGON", async () => {
		const holdRun = {
			run_id: "run4-hold",
			project_id: "p4",
			step: "step4" as const,
			status: "HOLD_CHECKPOINTED" as const,
			phase: "HOLD",
			attempt: 1,
			budget_tokens_used: 100,
			budget_turns_used: 2,
			elapsed_seconds: 5,
			last_seq: 4,
			pending_questions: [
				{
					question_id: "q1",
					title: "Confirm Primary Identifier",
					concept_name: "InstitutionalFiler",
					prompt: "Use CIK as primary identifier for Filer?",
					impact_if_locked: "Locks Hub business key to CIK",
					recommended_answer: "Yes, use CIK",
					reversibility: "HIGH_LOCK_IN" as const,
					source_agent: "survey" as const,
					sample_rows: ["id | cik", "1 | 0000102909"],
				},
			],
		};
		const cap: { ans: Record<string, unknown> | null } = { ans: null };
		let serverRun: Record<string, unknown> = holdRun;
		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			if (url.includes("/runs/run4-hold/events")) {
				return new Response("", {
					status: 200,
					headers: { "Content-Type": "text/event-stream" },
				});
			}
			if (
				url.endsWith("/ontology/runs/run4-hold/answers") &&
				init?.method === "POST"
			) {
				cap.ans = JSON.parse(String(init.body));
				serverRun = {
					...holdRun,
					status: "COMPLETED",
					pending_questions: [],
				};
				return jsonResp(serverRun);
			}
			if (url.endsWith("/runs/run4-hold")) return jsonResp(serverRun);
			if (url.includes("/runs")) return jsonResp([holdRun]);
			if (url.includes("/ontology/glossary")) {
				return jsonResp({
					revision_etag: "etag-1",
					terms: [],
					approved_count: 0,
					draft_count: 0,
				});
			}
			if (
				url.includes("/ontology/citations/resolve") &&
				init?.method === "POST"
			) {
				const b = JSON.parse(String(init.body));
				if (b.doc_id === "doc-absent")
					return problemResp(
						409,
						"SOURCE_BINARY_ABSENT",
						"Absent",
						"Binary absent",
					);
				return jsonResp({
					matched: true,
					source_kind: "canonical_text",
					char_start: null,
					char_end: null,
				});
			}
			if (url.includes("/evidence/documents/doc-canon/pages")) {
				return jsonResp([
					{
						doc_id: "doc-canon",
						page_number: 1,
						masked_text:
							"Registered   Institutional Filer once and Registered Institutional Filer twice.",
						is_scanned: false,
						scan_approved: true,
					},
				]);
			}
			if (url.endsWith("/ontology/fibo-qa") && init?.method === "POST") {
				return jsonResp({
					matches: [
						{
							concept_uri:
								"https://spec.edmcouncil.org/fibo/ontology/FND/Agents/Filer",
							label: "Filer",
							definition: "Entity filing reports",
							suggested_path: "PATH_A1",
							normalized_score: "0.95",
							raw_bm25: "4.20",
							parent_uri: null,
						},
					],
				});
			}
			return jsonResp({});
		}) as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/p4/concepts?tab=holds&run_id=run4-hold",
			activeStep4Run: holdRun,
			activeProject: {
				project_id: "p4",
				domain_namespace: "asset_management",
				has_active_lease: false,
				source_count: 1,
				table_count: 1,
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});

		const host = mount(React.createElement(BusinessConceptsPage));
		await settle();
		expect(FORBIDDEN_GUIDED_JARGON.test(host.textContent ?? "")).toBe(false);
		expect(host.querySelector("table.responsive-table")).not.toBeNull();
		await click(btn(host, "Submit Answer") as unknown as Element);
		expect(cap.ans).toEqual({ answers: { q1: "Yes, use CIK" } });

		expect(normalizeAlgA9bText("a\r\n b\t\tc")).toBe("a\n b c");
		const evHost = mount(
			React.createElement(EvidencePreviewPane, {
				projectId: "p4",
				citation: {
					doc_id: "doc-canon",
					page_number: 1,
					verbatim_quote: "Registered Institutional Filer",
					occurrence: 2,
					content_sha256: "abc12345",
				},
			}),
		);
		await settle();
		expect(evHost.querySelector("mark")?.textContent).toBe(
			"Registered Institutional Filer",
		);

		let stagedUri = "";
		const fHost = mount(
			React.createElement(AskFiboDrawer, {
				open: true,
				onClose: () => {},
				projectId: "p4",
				initialQuery: "Filer",
				canStageToDraft: true,
				onStageConcept: (m) => {
					stagedUri = m.concept_uri;
				},
			}),
		);
		await settle();
		expect(FORBIDDEN_GUIDED_JARGON.test(fHost.textContent ?? "")).toBe(false);
		await click(btn(fHost, "Copy IRI") as unknown as Element);
		expect(copiedText).toContain("fibo/ontology/FND/Agents/Filer");
		await click(btn(fHost, "Stage Concept") as unknown as Element);
		expect(stagedUri).toContain("FND/Agents/Filer");
		expect(typeof AgentIoDrawer).toBe("function");
	});

	test("BusinessConceptsPage renders RemediationList when discovery fails with AGENT_NOT_CONFIGURED", async () => {
		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			if (url.endsWith("/ontology/construct") && init?.method === "POST") {
				return jsonResp(
					{
						type: "urn:opendv:error:agent-not-configured",
						title: "Agent Not Configured",
						status: 422,
						detail: "Missing GEMINI_API_KEY",
						error_code: "AGENT_NOT_CONFIGURED",
						category: "Preconditions",
						waivable: false,
						rationale_required: false,
						instance: null,
						run_id: null,
						diagnostics: [],
						defect_report: null,
						remediation: {
							summary: "Configure GEMINI_API_KEY first.",
							actions: [
								{
									actor: "human",
									label: "Set key",
									command: "uv run opendv secrets set GEMINI_API_KEY --prompt",
									requires_tty: true,
								},
							],
						},
					},
					422,
				);
			}
			if (url.includes("/ontology/concepts?")) {
				return jsonResp({
					items: [],
					page: { limit: 50, offset: 0, total: 0, has_more: false },
					freshness: {
						is_stale: false,
						stale_reasons: [],
						ontology_rev_id: null,
						vault_ir_rev_id: null,
					},
				});
			}
			return jsonResp([]);
		}) as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/p4-snap/concepts?tab=explorer",
			activeProject: {
				project_id: "p4-snap",
				domain_namespace: "asset_management",
				has_active_lease: false,
				source_count: 1,
				table_count: 1,
				created_at: "t",
				updated_at: "t",
				settings_snapshot: { ...PROJ_SNAP, discovery_mode: "full_rebuild" },
			},
		});
		const host = mount(React.createElement(BusinessConceptsPage));
		await settle();
		await act(async () => void (await new Promise((r) => setTimeout(r, 40))));
		const discoverBtn = btn(host, "Discover Business Concepts");
		expect(discoverBtn).toBeTruthy();
		await click(discoverBtn as unknown as Element);
		expect(host.textContent).toContain("Configure GEMINI_API_KEY first.");
		expect(host.textContent).toContain(
			"uv run opendv secrets set GEMINI_API_KEY --prompt",
		);
	});
});

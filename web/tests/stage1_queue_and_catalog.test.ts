import { afterEach, describe, expect, test } from "bun:test";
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

const React = await import("react");
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { inferUploadKind } = await import("../src/api/openapi");
const { streamStage1JobEvents } = await import("../src/api/ingestionClient");
const { createInitialDirtyFlags, isExemptIntraRouteChange, useProjectStore } =
	await import("../src/store/projectStore");
const { SourceAttachPanel, UPLOAD_WINDOW_SIZE } = await import(
	"../src/components/SourceAttachPanel"
);
const { Stage1JobQueuePanel } = await import(
	"../src/components/Stage1JobQueuePanel"
);
const { Step3bScanView } = await import("../src/components/Step3bScanView");
const { SetupDataPage } = await import("../src/pages/SetupDataPage");
const { BusinessConceptsPage } = await import(
	"../src/pages/BusinessConceptsPage"
);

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
	connection_profiles: {},
};

const jsonResp = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});

const tick = (ms = 20) => new Promise<void>((r) => setTimeout(r, ms));
const settle = (ms = 20) => act(async () => void (await tick(ms)));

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
	for (const id of useProjectStore.getState().pendingUploadJobIds) {
		useProjectStore.getState().clearPendingUploadFile(id);
	}
	useProjectStore.getState().stopStage1Sse();
	useProjectStore.getState().abortRunSse();
	for (const r of roots) act(() => r.unmount());
	roots = [];
	win.document.body.innerHTML = "";
	globalThis.fetch = origFetch;
	useProjectStore.setState({
		currentUrl: "/",
		activeProject: null,
		projectsSummary: [],
		sources: [],
		documentMaps: [],
		parsingCapabilities: null,
		stage1Queue: null,
		stage1SseConnected: false,
		stage1CatalogRefreshTick: 0,
		stage1OcrRefreshTick: 0,
		lastCompletedOcrSourceId: null,
		pendingUploadJobIds: [],
		dirtyFlags: createInitialDirtyFlags(),
		lastProblem: null,
	});
});

describe("Phase 4 Stage 1 Upload Queue, Local OCR & Harmonized Catalog", () => {
	test("1. Multi-file upload clears DOM input immediately and caps concurrency at UPLOAD_WINDOW_SIZE=2", async () => {
		expect(UPLOAD_WINDOW_SIZE).toBe(2);
		expect(inferUploadKind("memo.txt")).toBe("domain_note");

		let activeUploads = 0;
		let peakUploads = 0;
		const uploadedNames: string[] = [];
		const resolvers: Array<() => void> = [];

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			if (url.endsWith("/stage1/upload") && init?.method === "POST") {
				activeUploads += 1;
				peakUploads = Math.max(peakUploads, activeUploads);
				const fd = init.body as FormData;
				const f = fd.get("file") as File;
				uploadedNames.push(f.name);
				const jobIdx = uploadedNames.length;
				await new Promise<void>((res) => {
					resolvers.push(res);
				});
				activeUploads -= 1;
				return jsonResp(
					{
						job_id: `job-${jobIdx}`,
						project_id: "p1",
						kind: "upload_ingest",
						status: "QUEUED",
						label: f.name,
						source_id: null,
						source_binary_sha256: null,
						attempt: 1,
						progress_current: 0,
						progress_total: 1,
						progress_phase: "queued",
						waiting_for_workspace_slot: false,
						retryable: true,
						error: null,
						created_at: "t",
					},
					202,
				);
			}
			if (url.endsWith("/stage1/jobs")) {
				return jsonResp({
					project_id: "p1",
					max_concurrency: 2,
					workspace_active_count: 0,
					queued_count: 0,
					running_count: 0,
					failed_count: 0,
					jobs: [],
					latest_seq: 0,
				});
			}
			if (url.includes("/stage1/jobs/events")) {
				return new Response(
					new ReadableStream({
						start(c) {
							c.enqueue(
								new TextEncoder().encode(
									'id: 0\nevent: snapshot\ndata: {"seq":0,"event_type":"snapshot","snapshot":{"project_id":"p1","max_concurrency":2,"workspace_active_count":0,"queued_count":0,"running_count":0,"failed_count":0,"jobs":[],"latest_seq":0}}\n\n',
								),
							);
							c.close();
						},
					}),
					{ status: 200, headers: { "Content-Type": "text/event-stream" } },
				);
			}
			return jsonResp([]);
		}) as typeof fetch;

		const host = mount(
			React.createElement(SourceAttachPanel, {
				projectId: "p1",
				onAttached: async () => {},
				onProblem: () => {},
			}),
		);
		const fileInput = host.querySelector(
			'input[type="file"]',
		) as HTMLInputElement;
		expect(fileInput.multiple).toBe(true);

		const selected = [
			new File(["a"], "one.csv", { type: "text/csv" }),
			new File(["b"], "two.csv", { type: "text/csv" }),
			new File(["c"], "note.txt", { type: "text/plain" }),
			new File(["d"], "doc.pdf", { type: "application/pdf" }),
		];
		Object.defineProperty(fileInput, "files", {
			value: selected,
			configurable: true,
		});
		await act(async () => {
			fileInput.dispatchEvent(
				new win.Event("change", { bubbles: true }) as unknown as Event,
			);
			await tick();
		});

		const form = fileInput.closest("form") as Element;
		const submitPromise = submitForm(form);
		await tick(10);
		expect(fileInput.value).toBe("");
		expect(peakUploads).toBeLessThanOrEqual(2);
		expect(uploadedNames.length).toBe(2);

		while (resolvers.length > 0 || uploadedNames.length < 4) {
			const nextRes = resolvers.shift();
			if (nextRes) nextRes();
			await tick(15);
		}
		await submitPromise;
		expect(uploadedNames.length).toBe(4);
		expect(useProjectStore.getState().pendingUploadJobIds.length).toBe(4);
	});

	test("2. Store-owned SseStreamParser stays live across Stage 1->2 navigation & Retry respects File handle", async () => {
		const ac = new AbortController();
		const eventsReceived: string[] = [];
		const mockSseFetch = (async () => {
			const enc = new TextEncoder();
			const stream = new ReadableStream({
				start(c) {
					c.enqueue(
						enc.encode(
							'id: 1\nevent: job_updated\ndata: {"seq":1,"event_type":"job_updated","job":{"job_id":"j1","project_id":"p2","kind":"upload_ingest","status":"RUNNING","label":"a.csv","progress_current":1,"progress_total":2,"progress_phase":"profiling"}}\n\n',
						),
					);
					c.close();
				},
			});
			return new Response(stream, {
				status: 200,
				headers: { "Content-Type": "text/event-stream" },
			});
		}) as unknown as typeof fetch;

		void streamStage1JobEvents({
			projectId: "p2",
			getLastSeq: () => 0,
			signal: ac.signal,
			fetchImpl: mockSseFetch,
			onEvent: (ev) => {
				eventsReceived.push(ev.event_type);
				ac.abort();
			},
		});
		await tick(40);
		expect(eventsReceived).toContain("job_updated");

		let retriedUploadCalls = 0;
		const deletedIds: string[] = [];
		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			if (url.endsWith("/stage1/upload") && init?.method === "POST") {
				retriedUploadCalls += 1;
				return jsonResp({
					job_id: "j-retried",
					project_id: "p2",
					kind: "upload_ingest",
					status: "QUEUED",
					label: "bad.csv",
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "queued",
					waiting_for_workspace_slot: false,
					retryable: true,
					error: null,
					created_at: "t",
				});
			}
			if (url.includes("/stage1/jobs/") && init?.method === "DELETE") {
				deletedIds.push(url.split("/").pop() ?? "");
				return new Response(null, { status: 204 });
			}
			if (url.endsWith("/stage1/jobs")) {
				return jsonResp({
					project_id: "p2",
					max_concurrency: 2,
					workspace_active_count: 0,
					queued_count: 1,
					running_count: 0,
					failed_count: 0,
					jobs: [],
					latest_seq: 3,
				});
			}
			return jsonResp({});
		}) as typeof fetch;

		const f = new File(["x"], "bad.csv");
		useProjectStore.getState().registerPendingUploadFile("j-fail", f);
		useProjectStore.getState().setStage1Queue({
			project_id: "p2",
			max_concurrency: 2,
			workspace_active_count: 0,
			queued_count: 0,
			running_count: 0,
			failed_count: 2,
			latest_seq: 2,
			jobs: [
				{
					job_id: "j-fail",
					project_id: "p2",
					kind: "upload_ingest",
					status: "FAILED",
					label: "bad.csv",
					source_id: null,
					source_binary_sha256: null,
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "failed",
					waiting_for_workspace_slot: false,
					retryable: true,
					error: {
						type: "urn:opendv:error:internal-server-error",
						title: "Upload Failed",
						status: 500,
						detail: "Transient IO error",
						error_code: "INTERNAL_SERVER_ERROR",
						category: "Execution",
						waivable: false,
						rationale_required: false,
						instance: null,
						run_id: null,
						context: null,
						diagnostics: [],
						defect_report: null,
						remediation: null,
					},
					created_at: "t",
				},
				{
					job_id: "j-nonretry",
					project_id: "p2",
					kind: "upload_ingest",
					status: "FAILED",
					label: "corrupt.xyz",
					source_id: null,
					source_binary_sha256: null,
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "failed",
					waiting_for_workspace_slot: false,
					retryable: false,
					error: null,
					created_at: "t",
				},
			],
		});

		const host = mount(
			React.createElement(Stage1JobQueuePanel, { projectId: "p2" }),
		);
		await settle();
		const retryBtn = btn(host, "Retry", true);
		expect(retryBtn).toBeTruthy();
		expect(retryBtn?.disabled).toBe(false);
		await click(retryBtn as unknown as Element);
		expect(retriedUploadCalls).toBe(1);
		expect(deletedIds).toContain("j-fail");

		// Simulate reload: File handle lost from memory -> Retry disabled with Re-select label
		useProjectStore.getState().clearPendingUploadFile("j-fail");
		useProjectStore.getState().setStage1Queue({
			project_id: "p2",
			max_concurrency: 2,
			workspace_active_count: 0,
			queued_count: 0,
			running_count: 0,
			failed_count: 1,
			latest_seq: 4,
			jobs: [
				{
					job_id: "j-lost",
					project_id: "p2",
					kind: "upload_ingest",
					status: "FAILED",
					label: "lost.csv",
					source_id: null,
					source_binary_sha256: null,
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "failed",
					waiting_for_workspace_slot: false,
					retryable: true,
					error: null,
					created_at: "t",
				},
			],
		});
		await settle();
		const reselectBtn = btn(host, "Re-select file to retry", true);
		expect(reselectBtn).toBeTruthy();
		expect(reselectBtn?.disabled).toBe(true);
	});

	test("3. DRIVER_MISSING gates OCR triggers & issue #263 note, while 0-page auto-approve skips confirmation", async () => {
		const calls: string[] = [];
		const docMap = {
			doc_id: "doc-ocr",
			filename: "sched.pdf",
			format: "pdf" as const,
			page_count: 2,
			approved_scan_pages: [],
			outline: [],
			pages: [
				{
					page_number: 1,
					char_count: 120,
					has_images: false,
					is_scanned_or_low_density: false,
					ocr_box_count: 0,
					canonical_text_sha256: "aaaa1111",
					heading_preview: "Summary",
				},
				{
					page_number: 2,
					char_count: 0,
					has_images: true,
					is_scanned_or_low_density: true,
					ocr_box_count: 0,
					canonical_text_sha256: "bbbb2222",
					heading_preview: "Scan",
				},
			],
		};

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.includes("/pages")) {
				return jsonResp([
					{
						doc_id: "doc-ocr",
						page_number: 1,
						masked_text: "Page 1 readable text",
						is_scanned: false,
						scan_approved: true,
					},
					{
						doc_id: "doc-ocr",
						page_number: 2,
						masked_text: "",
						is_scanned: true,
						scan_approved: false,
					},
				]);
			}
			if (url.endsWith("/stage1/ocr") && init?.method === "POST") {
				return jsonResp({
					job_id: "ocr-1",
					project_id: "p3",
					kind: "ocr_local",
					status: "QUEUED",
					label: "OCR: sched.pdf",
					source_id: "doc-ocr",
					attempt: 1,
					progress_current: 0,
					progress_total: 1,
					progress_phase: "queued",
					waiting_for_workspace_slot: false,
					retryable: true,
					created_at: "t",
				});
			}
			if (url.endsWith("/projects/p3/settings") && init?.method === "PATCH") {
				return jsonResp({
					project_id: "p3",
					domain_namespace: "finance",
					has_active_lease: false,
					source_count: 0,
					table_count: 0,
					open_wave_id: "wave-1",
					created_at: "t",
					updated_at: "t",
					settings_snapshot: { ...PROJ_SNAP, auto_approve_ocr: true },
				});
			}
			if (url.includes("/evidence/catalog")) {
				return jsonResp({
					items: [],
					counts: { total_tables: 0, total_docs: 0, needs_ocr_docs: 0 },
					page: { limit: 50, offset: 0, total: 0, has_more: false },
				});
			}
			return jsonResp([]);
		}) as typeof fetch;

		useProjectStore.setState({
			parsingCapabilities: {
				docx_available: true,
				pytesseract_available: false,
				tesseract_binary: null,
			},
			documentMaps: [docMap],
		});
		const scanHost = mount(
			React.createElement(Step3bScanView, {
				projectId: "p3",
				docMap,
				selectedDocId: "doc-ocr",
				inline: true,
				setProblem: () => {},
			}),
		);
		await settle();
		expect(scanHost.textContent).toContain("DRIVER_MISSING");
		expect(scanHost.textContent).toContain("issue #263");
		expect(scanHost.textContent).not.toContain("Allow unredacted external OCR");
		expect(btn(scanHost, "Approve & Run")?.disabled).toBe(true);

		// Enable Tesseract capability: submit triggers POST /stage1/ocr & refreshes on completion
		useProjectStore.setState({
			parsingCapabilities: {
				docx_available: true,
				pytesseract_available: true,
				tesseract_binary: "C:\\tesseract.exe",
			},
		});
		await settle();
		await click(
			scanHost.querySelector(
				'form.callout-coral input[type="checkbox"]',
			) as Element,
		);
		await setValue(
			scanHost.querySelector("form.callout-coral textarea") as Element,
			"Approve local OCR page 2",
		);
		await submitForm(scanHost.querySelector("form.callout-coral") as Element);
		expect(
			calls.some((c) => c.includes("POST /api/v1/projects/p3/stage1/ocr")),
		).toBe(true);
		const pagesCallsBefore = calls.filter((c) => c.includes("/pages")).length;
		act(() => {
			useProjectStore.setState((s) => ({
				stage1OcrRefreshTick: s.stage1OcrRefreshTick + 1,
				lastCompletedOcrSourceId: "doc-ocr",
			}));
		});
		await settle();
		expect(calls.filter((c) => c.includes("/pages")).length).toBeGreaterThan(
			pagesCallsBefore,
		);

		// SetupDataPage Auto-approve OCR with 0 pending pages skips confirmation
		useProjectStore.setState({
			currentUrl: "/projects/p3/setup",
			parsingCapabilities: {
				docx_available: true,
				pytesseract_available: true,
				tesseract_binary: "C:\\tesseract.exe",
			},
			documentMaps: [],
			sources: [],
			activeProject: {
				project_id: "p3",
				domain_namespace: "finance",
				has_active_lease: false,
				source_count: 0,
				table_count: 0,
				open_wave_id: "wave-1",
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});
		const pageHost = mount(React.createElement(SetupDataPage));
		await settle();
		const autoChk = [
			...pageHost.querySelectorAll('input[type="checkbox"]'),
		].find((el) =>
			el.parentElement?.textContent?.includes(
				"Auto-approve local Tesseract OCR",
			),
		) as HTMLInputElement;
		expect(autoChk).toBeTruthy();
		expect(autoChk.disabled).toBe(false);
		await click(autoChk);
		expect(pageHost.querySelector("dialog[open]")).toBeNull();
		expect(
			calls.some((c) => c.includes("PATCH /api/v1/projects/p3/settings")),
		).toBe(true);
	});

	test("4. Mutual exclusion: active lease locks Stage 1 and Stage 2 blocks active Stage 1 vs warns on failed", async () => {
		globalThis.fetch = (async (input) => {
			const url = String(input);
			if (url.includes("/evidence/catalog")) {
				return jsonResp({
					items: [],
					counts: { total_tables: 0, total_docs: 0, needs_ocr_docs: 0 },
					page: { limit: 50, offset: 0, total: 0, has_more: false },
				});
			}
			if (url.includes("/ontology/concepts")) {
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
			currentUrl: "/projects/p4/setup",
			activeProject: {
				project_id: "p4",
				domain_namespace: "finance",
				has_active_lease: true,
				source_count: 0,
				table_count: 0,
				open_wave_id: "wave-1",
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});
		const s1Host = mount(React.createElement(SetupDataPage));
		await settle();
		expect(s1Host.textContent).toContain("Project Locked (Active Run)");
		const upInput = s1Host.querySelector(
			'input[type="file"]',
		) as HTMLInputElement;
		expect(upInput.disabled).toBe(true);

		// Stage 2: active QUEUED Stage 1 job disables Discovery
		useProjectStore.setState({
			currentUrl: "/projects/p4/concepts?tab=explorer",
			stage1Queue: {
				project_id: "p4",
				max_concurrency: 2,
				workspace_active_count: 1,
				queued_count: 0,
				running_count: 1,
				failed_count: 0,
				latest_seq: 1,
				jobs: [
					{
						job_id: "j-run",
						project_id: "p4",
						kind: "upload_ingest",
						status: "RUNNING",
						label: "x.csv",
						attempt: 1,
						progress_current: 0,
						progress_total: 1,
						progress_phase: "profiling",
						waiting_for_workspace_slot: false,
						retryable: false,
						created_at: "t",
					},
				],
			},
		});
		const s2Host = mount(React.createElement(BusinessConceptsPage));
		await settle();
		expect(s2Host.textContent).toContain("Stage 1 Ingestion Active");
		expect(btn(s2Host, "Discover Business Concepts")?.disabled).toBe(true);

		// FAILED-only Stage 1 job warns without blocking Discovery
		useProjectStore.setState({
			stage1Queue: {
				project_id: "p4",
				max_concurrency: 2,
				workspace_active_count: 0,
				queued_count: 0,
				running_count: 0,
				failed_count: 1,
				latest_seq: 2,
				jobs: [
					{
						job_id: "j-bad",
						project_id: "p4",
						kind: "ocr_local",
						status: "FAILED",
						label: "bad.pdf",
						attempt: 1,
						progress_current: 0,
						progress_total: 1,
						progress_phase: "failed",
						waiting_for_workspace_slot: false,
						retryable: true,
						created_at: "t",
					},
				],
			},
		});
		await settle();
		expect(s2Host.textContent).toContain("Stage 1 job(s) failed");
		expect(btn(s2Host, "Discover Business Concepts")?.disabled).toBe(false);
		expect(btn(s2Host, "Dismiss", true)).toBeTruthy();
	});

	test("5. Sources Detach <dialog>, Catalog Needs OCR + debounce, sourceId preview & ?tab=scan&doc= deep link", async () => {
		const calls: string[] = [];
		const previewUrls: string[] = [];
		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.includes("/evidence/catalog")) {
				return jsonResp({
					items: [
						{
							entry_id: "tbl-1",
							entry_kind: "table",
							source_id: "src-csv",
							source_name: "accts.csv",
							source_kind: "csv",
							title: "accounts",
							cluster_id: "core",
							col_count: 3,
							pii_col_count: 1,
							badge: "NEW",
						},
						{
							entry_id: "doc-pdf",
							entry_kind: "document",
							source_id: "src-pdf",
							source_name: "sched.pdf",
							source_kind: "pdf",
							title: "sched.pdf",
							page_count: 3,
							scanned_page_count: 1,
							ocr_completed_pages: 0,
							pages_needing_ocr: 1,
							ocr_status: "NEEDS_OCR_APPROVAL",
						},
					],
					counts: { total_tables: 1, total_docs: 1, needs_ocr_docs: 1 },
					page: { limit: 50, offset: 0, total: 2, has_more: false },
				});
			}
			if (url.includes("/evidence/tables/tbl-1")) {
				previewUrls.push(url);
				return jsonResp({
					table_id: "tbl-1",
					source_id: "src-csv",
					columns: ["id"],
					rows: [["1"]],
					total_rows: 1,
				});
			}
			if (url.includes("/pages")) {
				return jsonResp([
					{
						doc_id: "src-pdf",
						page_number: 1,
						masked_text: "Text p1",
						is_scanned: false,
						scan_approved: true,
					},
				]);
			}
			if (url.endsWith("/sources")) {
				return jsonResp([
					{
						source_id: "src-csv",
						kind: "csv",
						uri_or_filename: "accts.csv",
						status: "READY_OFFLINE",
						table_count: 1,
						attached_at: "t",
					},
					{
						source_id: "src-pdf",
						kind: "pdf",
						uri_or_filename: "sched.pdf",
						status: "READY_OFFLINE",
						table_count: 0,
						attached_at: "t",
					},
				]);
			}
			if (url.endsWith("/sources/src-csv") && init?.method === "DELETE") {
				return new Response(null, { status: 204 });
			}
			return jsonResp([]);
		}) as typeof fetch;

		expect(
			isExemptIntraRouteChange(
				"/projects/p5/setup",
				"/projects/p5/setup?tab=scan&doc=src-pdf",
			),
		).toBe(true);

		useProjectStore.setState({
			currentUrl: "/projects/p5/setup?tab=scan&doc=src-pdf",
			sources: [
				{
					source_id: "src-csv",
					kind: "csv",
					uri_or_filename: "accts.csv",
					status: "READY_OFFLINE",
					table_count: 1,
					attached_at: "t",
				},
				{
					source_id: "src-pdf",
					kind: "pdf",
					uri_or_filename: "sched.pdf",
					status: "READY_OFFLINE",
					table_count: 0,
					attached_at: "t",
				},
			],
			documentMaps: [
				{
					doc_id: "src-pdf",
					filename: "sched.pdf",
					format: "pdf",
					page_count: 1,
					approved_scan_pages: [],
					outline: [],
					pages: [],
				},
			],
			activeProject: {
				project_id: "p5",
				domain_namespace: "finance",
				has_active_lease: false,
				source_count: 2,
				table_count: 1,
				open_wave_id: "wave-1",
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});

		const host = mount(React.createElement(SetupDataPage));
		await settle(40);
		expect(host.textContent).toContain("From: sched.pdf (src-pdf)");

		// Click table row to verify source_id forwarding on previewTable
		const acctRowBtn = btn(host, "accounts", true);
		expect(acctRowBtn).toBeTruthy();
		await click(acctRowBtn as unknown as Element);
		expect(previewUrls.some((u) => u.includes("source_id=src-csv"))).toBe(true);

		// Debounced 250ms Catalog search
		const searchInput = host.querySelector(
			'input[aria-label="Filter catalog entries"]',
		) as Element;
		await setValue(searchInput, "sched");
		await settle(290);
		expect(calls.some((c) => c.includes("q=sched"))).toBe(true);

		// Needs OCR filter chip
		const needsOcrBtn = btn(host, "Needs OCR (1)");
		expect(needsOcrBtn).toBeTruthy();
		await click(needsOcrBtn as unknown as Element);
		expect(calls.some((c) => c.includes("needs_ocr=true"))).toBe(true);

		// Sources (N) tab -> Detach accessible <dialog>
		await click(btn(host, "Sources (2)") as unknown as Element);
		const detachBtn = btn(host, "Detach", true);
		expect(detachBtn).toBeTruthy();
		await click(detachBtn as unknown as Element);
		const dlg = host.querySelector("dialog[open]") as Element;
		expect(dlg).not.toBeNull();
		expect(dlg.textContent).toContain("1 cataloged table(s)");
		await click(btn(dlg, "Confirm Detach", true) as unknown as Element);
		expect(
			calls.some((c) => c.startsWith("DELETE /api/v1/projects/p5/sources/")),
		).toBe(true);
	});

	test("6. SSE catalog refresh syncs documentMaps/sources and chip switch auto-selects visible document", async () => {
		const calls: string[] = [];
		const previewUrls: string[] = [];
		const tableItem = {
			entry_id: "src-csv:accounts",
			entry_kind: "table" as const,
			source_id: "src-csv",
			source_name: "accts.csv",
			source_kind: "csv",
			title: "accounts",
			cluster_id: "core",
			col_count: 1,
			pii_col_count: 0,
			badge: "NEW",
		};
		const docItem = {
			entry_id: "src-md",
			entry_kind: "document" as const,
			source_id: "src-md",
			source_name: "notes.md",
			source_kind: "markdown",
			title: "notes.md",
			page_count: 1,
			scanned_page_count: 0,
			ocr_completed_pages: 0,
			pages_needing_ocr: 0,
			ocr_status: "TEXT_READY",
		};
		let includeDoc = false;

		globalThis.fetch = (async (input, init) => {
			const url = String(input);
			calls.push(`${init?.method ?? "GET"} ${url}`);
			if (url.includes("/evidence/catalog")) {
				if (url.includes("kind=document")) {
					return jsonResp({
						items: includeDoc ? [docItem] : [],
						counts: {
							total_tables: 1,
							total_docs: includeDoc ? 1 : 0,
							needs_ocr_docs: 0,
						},
						page: {
							limit: 50,
							offset: 0,
							total: includeDoc ? 1 : 0,
							has_more: false,
						},
					});
				}
				const items = includeDoc ? [tableItem, docItem] : [tableItem];
				return jsonResp({
					items,
					counts: {
						total_tables: 1,
						total_docs: includeDoc ? 1 : 0,
						needs_ocr_docs: 0,
					},
					page: {
						limit: 50,
						offset: 0,
						total: items.length,
						has_more: false,
					},
				});
			}
			if (url.includes("/evidence/tables/src-csv%3Aaccounts")) {
				previewUrls.push(url);
				return jsonResp({
					table_id: "src-csv:accounts",
					source_id: "src-csv",
					columns: ["acct_id"],
					rows: [["A-101"]],
					total_rows: 1,
				});
			}
			if (url.endsWith("/evidence/documents/map")) {
				return jsonResp(
					includeDoc
						? [
								{
									doc_id: "src-md",
									filename: "notes.md",
									format: "markdown",
									page_count: 1,
									approved_scan_pages: [],
									outline: [],
									pages: [],
								},
							]
						: [],
				);
			}
			if (url.includes("/evidence/documents/src-md/pages")) {
				return jsonResp([
					{
						doc_id: "src-md",
						page_number: 1,
						masked_text: "# Notes Domain Guide",
						is_scanned: false,
						scan_approved: false,
					},
				]);
			}
			if (url.endsWith("/sources")) {
				return jsonResp([
					{
						source_id: "src-csv",
						kind: "csv",
						uri_or_filename: "accts.csv",
						status: "READY_OFFLINE",
						table_count: 1,
						attached_at: "t",
					},
				]);
			}
			return jsonResp([]);
		}) as typeof fetch;

		useProjectStore.setState({
			currentUrl: "/projects/p6/setup",
			sources: [],
			documentMaps: [],
			activeProject: {
				project_id: "p6",
				domain_namespace: "finance",
				has_active_lease: false,
				source_count: 1,
				table_count: 1,
				open_wave_id: "wave-1",
				created_at: "t",
				updated_at: "t",
				settings_snapshot: PROJ_SNAP,
			},
		});

		const host = mount(React.createElement(SetupDataPage));
		await settle(40);
		expect(previewUrls.some((u) => u.includes("source_id=src-csv"))).toBe(true);
		expect(host.textContent).toContain("A-101");

		// Simulate SSE async document completion incrementing stage1CatalogRefreshTick
		includeDoc = true;
		calls.length = 0;
		act(() => {
			useProjectStore.setState((s) => ({
				stage1CatalogRefreshTick: s.stage1CatalogRefreshTick + 1,
			}));
		});
		await settle(40);
		expect(
			calls.some((c) =>
				c.endsWith("/api/v1/projects/p6/evidence/documents/map"),
			),
		).toBe(true);
		expect(calls.some((c) => c.endsWith("/api/v1/projects/p6/sources"))).toBe(
			true,
		);

		// Switching chip to Documents auto-selects & previews notes.md even when a table was selected
		await click(btn(host, "Documents (1)") as unknown as Element);
		await settle(40);
		expect(host.textContent).toContain("# Notes Domain Guide");
	});

	test("9. setStage1Queue ignores stale snapshots with lower latest_seq for same project", () => {
		const mkSnapshot = (
			projectId: string,
			latestSeq: number,
			status: "RUNNING" | "COMPLETED",
		) => ({
			project_id: projectId,
			max_concurrency: 2,
			workspace_active_count: status === "RUNNING" ? 1 : 0,
			queued_count: 0,
			running_count: status === "RUNNING" ? 1 : 0,
			failed_count: 0,
			latest_seq: latestSeq,
			jobs: [
				{
					job_id: "j-done",
					project_id: projectId,
					kind: "upload_ingest" as const,
					status,
					label: "am_stewardship_domain_notes.md",
					source_id: status === "COMPLETED" ? "src-1" : null,
					source_binary_sha256: null,
					attempt: 1,
					progress_current: status === "COMPLETED" ? 1 : 0,
					progress_total: 1,
					progress_phase:
						status === "COMPLETED"
							? ("completed" as const)
							: ("profiling" as const),
					waiting_for_workspace_slot: false,
					retryable: false,
					error: null,
					created_at: "t",
				},
			],
		});

		useProjectStore
			.getState()
			.setStage1Queue(mkSnapshot("p-race", 4, "COMPLETED"));
		expect(useProjectStore.getState().stage1Queue?.latest_seq).toBe(4);
		expect(useProjectStore.getState().stage1Queue?.jobs?.[0]?.status).toBe(
			"COMPLETED",
		);

		// Stale HTTP snapshot arriving after SSE seq 4 must not overwrite COMPLETED back to RUNNING
		useProjectStore
			.getState()
			.setStage1Queue(mkSnapshot("p-race", 3, "RUNNING"));
		expect(useProjectStore.getState().stage1Queue?.latest_seq).toBe(4);
		expect(useProjectStore.getState().stage1Queue?.jobs?.[0]?.status).toBe(
			"COMPLETED",
		);

		// Newer snapshot for same project updates cleanly
		useProjectStore
			.getState()
			.setStage1Queue(mkSnapshot("p-race", 5, "COMPLETED"));
		expect(useProjectStore.getState().stage1Queue?.latest_seq).toBe(5);

		// Different project replaces snapshot even with lower seq
		useProjectStore
			.getState()
			.setStage1Queue(mkSnapshot("p-other", 0, "RUNNING"));
		expect(useProjectStore.getState().stage1Queue?.project_id).toBe("p-other");
		expect(useProjectStore.getState().stage1Queue?.latest_seq).toBe(0);

		// Null clears queue state
		useProjectStore.getState().setStage1Queue(null);
		expect(useProjectStore.getState().stage1Queue).toBeNull();
	});
});

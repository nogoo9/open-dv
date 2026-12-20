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
const { api } = await import("../src/api/client");
const { TargetDdlPanel } = await import("../src/components/TargetDdlPanel");
const { WaveSealBar } = await import("../src/components/WaveSealBar");

import type { ProjectState } from "../src/api/openapi";

const origFetch = globalThis.fetch;

afterEach(() => {
	globalThis.fetch = origFetch;
});

function mkProject(over: Partial<ProjectState> = {}): ProjectState {
	return {
		project_id: "p1",
		domain_namespace: "asset_management",
		active_ontology_rev_id: "ont-1",
		open_wave_id: "wave-1",
		latest_sealed_wave_id: null,
		active_vault_ir_rev_id: "ir-1",
		has_active_lease: false,
		source_count: 1,
		table_count: 1,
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
	};
}

describe("Phase 3 DDL export and Wave sealing", () => {
	test("storage target file & bundle API helpers hit canonical endpoints", async () => {
		const calls: Array<{ url: string; method: string }> = [];
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = typeof input === "string" ? input : input.toString();
			calls.push({ url, method: init?.method ?? "GET" });
			if (url.endsWith("/files")) {
				return new Response(
					JSON.stringify([
						{
							relpath: "ddl/01_hubs.sql",
							kind: "ddl",
							size_bytes: 28,
							sha256: "a".repeat(64),
						},
					]),
				);
			}
			if (url.includes("/file?path=")) {
				return new Response("CREATE TABLE hub_acct ();");
			}
			if (url.endsWith("/bundle")) {
				return new Response(new Uint8Array([0x50, 0x4b, 0x05, 0x06]), {
					headers: { "content-type": "application/zip" },
				});
			}
			if (url.endsWith("/seal")) {
				return new Response(
					JSON.stringify({
						project_id: "p1",
						wave_id: "wave-1",
						sealed_at: "2026-01-01T00:00:00Z",
						pinned_count: 3,
						lease_fence_epoch: 2,
					}),
				);
			}
			return new Response("{}", { status: 404 });
		}) as unknown as typeof fetch;

		const files = await api.listStorageTargetFiles("p1", "duckdb_local");
		expect(files).toHaveLength(1);
		expect(files[0]?.relpath).toBe("ddl/01_hubs.sql");

		const sql = await api.getStorageTargetFile(
			"p1",
			"duckdb_local",
			"ddl/01_hubs.sql",
		);
		expect(sql).toContain("CREATE TABLE hub_acct");

		const blob = await api.downloadStorageTargetBundle("p1", "duckdb_local");
		expect(blob.size).toBe(4);

		const sealResp = await api.sealWave("p1", "wave-1");
		expect(sealResp.wave_id).toBe("wave-1");
		expect(sealResp.pinned_count).toBe(3);

		expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
			"GET /api/v1/projects/p1/storage/targets/duckdb_local/files",
			"GET /api/v1/projects/p1/storage/targets/duckdb_local/file?path=ddl%2F01_hubs.sql",
			"GET /api/v1/projects/p1/storage/targets/duckdb_local/bundle",
			"POST /api/v1/projects/p1/waves/wave-1/seal",
		]);
	});

	test("TargetDdlPanel loads compiled SQL preview and exposes ZIP download button", async () => {
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = typeof input === "string" ? input : input.toString();
			if (url.endsWith("/files")) {
				return new Response(
					JSON.stringify([
						{
							relpath: "target_manifest.json",
							kind: "manifest",
							size_bytes: 12,
							sha256: "b".repeat(64),
						},
						{
							relpath: "01_hubs.sql",
							kind: "ddl",
							size_bytes: 24,
							sha256: "c".repeat(64),
						},
					]),
				);
			}
			if (url.includes("/file?path=")) {
				return new Response("CREATE TABLE hub_asset (hk_asset TEXT);");
			}
			return new Response(new Uint8Array([1, 2, 3]));
		}) as unknown as typeof fetch;

		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as Element);
		flushSync(() => {
			root.render(
				createElement(TargetDdlPanel, {
					projectId: "p1",
					targetId: "duckdb_local",
					compiledWaveKey: 1,
				}),
			);
		});
		await new Promise((r) => setTimeout(r, 30));
		expect(container.textContent).toContain("Download Compiled DDL (.zip)");
		expect(container.textContent).toContain("01_hubs.sql");
		expect(container.textContent).toContain("CREATE TABLE hub_asset");
		const filterInput = container.querySelector(
			'input[aria-label="Filter generated files"]',
		) as HTMLInputElement | null;
		expect(filterInput).not.toBeNull();
		flushSync(() => root.unmount());
		container.remove();
	});

	test("TargetDdlPanel never requests previous target file path when switching targets", async () => {
		const requestedUrls: string[] = [];
		globalThis.fetch = (async (input: RequestInfo | URL) => {
			const url = typeof input === "string" ? input : input.toString();
			requestedUrls.push(url);
			if (url.includes("/targets/duckdb_local/files")) {
				return new Response(
					JSON.stringify([
						{
							relpath: "ddl/full_schema_w1.sql",
							kind: "ddl",
							size_bytes: 24,
							sha256: "a".repeat(64),
						},
					]),
				);
			}
			if (url.includes("/targets/dbt/files")) {
				return new Response(
					JSON.stringify([
						{
							relpath: "models/Z1_staging/stg_orders.sql",
							kind: "dbt",
							size_bytes: 18,
							sha256: "b".repeat(64),
						},
					]),
				);
			}
			if (url.includes("/targets/dbt/file?path=ddl%2Ffull_schema_w1.sql")) {
				return new Response(JSON.stringify({ detail: "Not found" }), {
					status: 404,
				});
			}
			return new Response("SELECT 1;");
		}) as unknown as typeof fetch;

		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as Element);
		flushSync(() => {
			root.render(
				createElement(TargetDdlPanel, {
					projectId: "p1",
					targetId: "duckdb_local",
					compiledWaveKey: 1,
				}),
			);
		});
		await new Promise((r) => setTimeout(r, 30));
		flushSync(() => {
			root.render(
				createElement(TargetDdlPanel, {
					projectId: "p1",
					targetId: "dbt",
					compiledWaveKey: 1,
				}),
			);
		});
		await new Promise((r) => setTimeout(r, 30));
		expect(
			requestedUrls.some((u) =>
				u.includes("/targets/dbt/file?path=ddl%2Ffull_schema_w1.sql"),
			),
		).toBe(false);
		expect(container.textContent).toContain("models/Z1_staging/stg_orders.sql");
		expect(container.textContent).not.toContain("Not found");
		flushSync(() => root.unmount());
		container.remove();
	});

	test("WaveSealBar seals open wave via native dialog confirmation and invokes onSealed", async () => {
		let sealedCalled = false;
		let confirmCalled = false;
		const winObj = win as unknown as { confirm?: () => boolean };
		const origConfirm = winObj.confirm;
		winObj.confirm = () => {
			confirmCalled = true;
			return true;
		};
		globalThis.fetch = (async (
			input: RequestInfo | URL,
			init?: RequestInit,
		) => {
			const url = typeof input === "string" ? input : input.toString();
			if (url.endsWith("/waves/wave-1/seal") && init?.method === "POST") {
				return new Response(
					JSON.stringify({
						project_id: "p1",
						wave_id: "wave-1",
						sealed_at: "2026-01-01T00:00:00Z",
						pinned_count: 2,
						lease_fence_epoch: 2,
					}),
				);
			}
			return new Response("{}", { status: 404 });
		}) as unknown as typeof fetch;

		const container = win.document.createElement("div");
		win.document.body.appendChild(container);
		const root = createRoot(container as unknown as Element);
		try {
			flushSync(() => {
				root.render(
					createElement(WaveSealBar, {
						projectId: "p1",
						project: mkProject(),
						onSealed: () => {
							sealedCalled = true;
						},
					}),
				);
			});
			const btn = Array.from(container.querySelectorAll("button")).find((b) =>
				b.textContent?.includes("Seal Wave (wave-1)"),
			);
			expect(btn).toBeTruthy();
			btn?.click();
			await new Promise((r) => setTimeout(r, 20));
			expect(confirmCalled).toBe(false);
			const dlg = container.querySelector("dialog");
			expect(dlg?.hasAttribute("open")).toBe(true);
			const confirmBtn = Array.from(
				container.querySelectorAll("dialog button"),
			).find((b) => b.textContent?.includes("Confirm Seal (wave-1)")) as
				| HTMLButtonElement
				| undefined;
			expect(confirmBtn).toBeTruthy();
			confirmBtn?.click();
			await new Promise((r) => setTimeout(r, 30));
			expect(sealedCalled).toBe(true);
			expect(container.textContent).toContain("Wave wave-1 sealed");
		} finally {
			winObj.confirm = origConfirm;
			flushSync(() => root.unmount());
			container.remove();
		}
	});
});

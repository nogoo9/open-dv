import { mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { type Page, type TestInfo, expect, test } from "@playwright/test";

const publicAmDir = resolve(
	dirname(fileURLToPath(import.meta.url)),
	"../../data/public_am",
);

const e2ePort = process.env.OPENDV_E2E_PORT || "8420";
const EXPECTED_FONTS = [
	"dm-sans-latin.woff2",
	"instrument-serif-latin.woff2",
	"jetbrains-mono-latin.woff2",
];

type AllowedFailure = {
	urlPattern: RegExp;
	statuses: number[];
};

interface TelemetryGuard {
	requests: { url: string; method: string }[];
	fontStatuses: Record<string, number>;
	consoleErrors: string[];
	pageErrors: string[];
	unexpectedResponses: { url: string; status: number }[];
	allowFailure<T>(
		urlPattern: RegExp,
		statuses: number[],
		fn: () => Promise<T>,
	): Promise<T>;
	assertClean(requireAllFonts?: boolean): void;
}

function attachGuards(page: Page): TelemetryGuard {
	const requests: { url: string; method: string }[] = [];
	const fontStatuses: Record<string, number> = {};
	const consoleErrors: string[] = [];
	const pageErrors: string[] = [];
	const unexpectedResponses: { url: string; status: number }[] = [];
	const activeAllowlist: AllowedFailure[] = [];

	page.on("console", (msg) => {
		if (msg.type() === "error") {
			const text = msg.text();
			const expectedResourceErr =
				text.startsWith("Failed to load resource:") &&
				activeAllowlist.some((rule) =>
					rule.statuses.some((s) => text.includes(String(s))),
				);
			if (!expectedResourceErr) consoleErrors.push(text);
		}
	});
	page.on("pageerror", (err) => {
		pageErrors.push(err.message);
	});
	page.on("request", (req) => {
		const url = req.url();
		requests.push({ url, method: req.method() });
		const okScheme =
			url.startsWith(`http://127.0.0.1:${e2ePort}/`) ||
			url.startsWith(`http://localhost:${e2ePort}/`) ||
			url.startsWith("data:") ||
			url.startsWith("blob:");
		if (!okScheme) {
			unexpectedResponses.push({ url: `EXTERNAL_REQUEST:${url}`, status: 0 });
		}
	});
	page.on("response", (res) => {
		const url = res.url();
		const status = res.status();
		if (url.includes("/assets/fonts/") && url.endsWith(".woff2")) {
			const name = url.split("/").pop() ?? url;
			fontStatuses[name] = status;
		}
		if (status >= 400) {
			const allowed = activeAllowlist.some(
				(rule) => rule.urlPattern.test(url) && rule.statuses.includes(status),
			);
			if (!allowed) unexpectedResponses.push({ url, status });
		}
	});

	return {
		requests,
		fontStatuses,
		consoleErrors,
		pageErrors,
		unexpectedResponses,
		async allowFailure<T>(
			urlPattern: RegExp,
			statuses: number[],
			fn: () => Promise<T>,
		): Promise<T> {
			const rule: AllowedFailure = { urlPattern, statuses };
			activeAllowlist.push(rule);
			try {
				return await fn();
			} finally {
				const idx = activeAllowlist.indexOf(rule);
				if (idx >= 0) activeAllowlist.splice(idx, 1);
			}
		},
		assertClean(requireAllFonts = true) {
			expect(unexpectedResponses, "zero unexpected HTTP >= 400").toEqual([]);
			expect(consoleErrors, "zero console.error").toEqual([]);
			expect(pageErrors, "zero uncaught pageerror").toEqual([]);
			if (requireAllFonts) {
				for (const f of EXPECTED_FONTS) {
					expect(fontStatuses[f], `bundled font ${f} loaded 200`).toBe(200);
				}
			}
		},
	};
}

async function assertLayoutAndA11y(page: Page) {
	const metrics = await page.evaluate(() => ({
		scrollWidth: document.documentElement.scrollWidth,
		innerWidth: window.innerWidth,
		hasHeader: Boolean(document.querySelector("header")),
		hasMain: Boolean(document.querySelector("main")),
		hasNav: Boolean(document.querySelector("nav")),
		liveInDialog: document.querySelectorAll("dialog [aria-live], dialog output")
			.length,
	}));
	expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.innerWidth);
	expect(metrics.hasHeader).toBe(true);
	expect(metrics.hasMain).toBe(true);
	expect(metrics.hasNav).toBe(true);
	expect(metrics.liveInDialog).toBe(0);
}

async function shot(page: Page, testInfo: TestInfo, filename: string) {
	const dir = process.env.OPENDV_SCREENSHOT_DIR;
	if (dir) {
		mkdirSync(dir, { recursive: true });
		await page.screenshot({ path: join(dir, filename), fullPage: false });
		return;
	}
	await page.screenshot({
		path: testInfo.outputPath(filename),
		fullPage: false,
	});
}

async function attachPathSource(page: Page, kind: string, relPath: string) {
	await page.getByRole("button", { name: "Path / Databricks" }).click();
	await page.getByLabel("Source kind").selectOption(kind);
	await page.getByLabel("Workspace path or URI").fill(relPath);
	await page.getByRole("button", { name: "Attach", exact: true }).click();
	const baseName = relPath.split("/").pop() ?? relPath;
	const evidenceBrowser = page.locator("section.panel").filter({
		has: page.getByRole("tablist", { name: "Evidence browser" }),
	});
	await expect(
		evidenceBrowser.locator("table").getByText(baseName).first(),
	).toBeVisible({
		timeout: 15_000,
	});
}

async function assertYamlCodeEditorVisible(
	page: Page,
	ariaLabel: string,
	expectedSubstring?: string | RegExp,
) {
	const shell = page
		.locator(".yaml-code-editor")
		.filter({
			has: page.locator(
				`.cm-content[aria-label="${ariaLabel}"], textarea[aria-label="${ariaLabel}"], pre[aria-label="${ariaLabel}"]`,
			),
		})
		.first();
	await expect(shell).toBeVisible({ timeout: 10_000 });
	const editorTarget = shell
		.locator(
			`.cm-content[aria-label="${ariaLabel}"], textarea[aria-label="${ariaLabel}"], pre[aria-label="${ariaLabel}"]`,
		)
		.first();
	await expect(editorTarget).toBeVisible({ timeout: 10_000 });
	if (expectedSubstring) {
		await expect(shell).toContainText(expectedSubstring);
	}
	return editorTarget;
}

async function runStage2Cuj1To4Scenario(
	page: Page,
	viewport: { width: number; height: number },
) {
	await page.setViewportSize(viewport);
	const guard = attachGuards(page);

	const pid = "cuj-custody-w2";
	const freshness = {
		project_id: pid,
		wave_id: "wave-2",
		wave_status: "OPEN",
		sources_fingerprint: "fp-cuj-w2",
		elapsed_ms: 8,
		is_stale: false,
		stale_reasons: [],
		ontology_rev_id: "ont-1.0.0",
		vault_ir_rev_id: null,
	};
	const patchMergedYaml = [
		"version: 1",
		"terms:",
		"  Custodian:",
		"    kind: entity",
		"    label: Custodian",
		"    definition: Safekeeping sub-custodian bank",
		"    aliases:",
		"      - Depositary",
		"  settlement_status:",
		"    kind: code",
		"    label: Settlement Status",
		"    domain_entity: Custodian",
		"    allowed_values:",
		"      - SETTLED",
		"      - FAILED",
	].join("\n");

	let glossaryApproved = false;
	let committed = false;
	const captured: {
		approveBody: Record<string, unknown> | null;
		commitBody: Record<string, unknown> | null;
	} = { approveBody: null, commitBody: null };

	await page.route("**/api/v1/**", async (route) => {
		const req = route.request();
		const u = new URL(req.url());
		const path = u.pathname;
		const json = (body: unknown, status = 200) =>
			route.fulfill({
				status,
				contentType: "application/json",
				body: JSON.stringify(body),
			});

		if (path === "/api/v1/health") {
			return json({ status: "ok", version: "2.0.0" });
		}
		if (path === "/api/v1/settings") {
			return json({
				schema_version: "2.0",
				harness_provider: "agy",
				cegar_policy: "balanced",
				v7_critic_tier: "FRONTIER_CRITIC",
				dbt_sql_dialect: "duckdb",
				secret_backend: "user_state_file",
				secret_precedence: "store_first",
				max_turns: null,
				max_tokens: null,
				timeout_seconds: null,
				model_overrides: {},
				connection_profiles: {},
				trusted_workspaces: [],
				updated_at: "2026-12-01T00:00:00Z",
			});
		}
		if (path === "/api/v1/agents/readiness") {
			return json({
				providers: [
					{
						provider: "agy",
						status: "VERIFIED",
						credential_source: "cli_login",
						missing_prereqs: [],
						available_models: [],
						active_run: false,
						remediation: null,
					},
				],
			});
		}
		if (path === "/api/v1/projects") {
			return json([
				{
					project_id: pid,
					domain_namespace: "custody_ops",
					updated_at: "2026-12-01T00:00:00Z",
				},
			]);
		}
		if (path === `/api/v1/projects/${pid}`) {
			return json({
				project_id: pid,
				domain_namespace: "custody_ops",
				active_ontology_rev_id: committed ? "ont-1.1.0" : "ont-1.0.0",
				open_wave_id: "wave-2",
				latest_sealed_wave_id: "wave-1",
				active_vault_ir_rev_id: null,
				has_active_lease: false,
				source_count: 1,
				table_count: 1,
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
				},
			});
		}
		if (path === `/api/v1/projects/${pid}/sources`) return json([]);
		if (path === `/api/v1/projects/${pid}/evidence/documents/map`)
			return json([]);
		if (path === `/api/v1/projects/${pid}/vault/status`) {
			return json({
				has_vault_ir: false,
				needs_rebuild: false,
				is_certified: false,
				active_wave_id: "wave-2",
				freshness,
			});
		}
		if (path === `/api/v1/projects/${pid}/runs`) {
			return json([
				glossaryApproved
					? {
							run_id: "run4-resumed",
							project_id: pid,
							step: "step4",
							status: "COMPLETED",
							phase: "review_commit",
							attempt: 1,
							last_seq: 4,
							budget_turns_used: 4,
							budget_tokens_used: 3200,
							elapsed_seconds: 12,
							effective_max_turns: 24,
							effective_max_tokens: 300_000,
							effective_timeout_seconds: 600,
							policy: "balanced",
							pending_questions: [],
						}
					: {
							run_id: "run4-hold",
							project_id: pid,
							step: "step4",
							status: "HOLD_CHECKPOINTED",
							phase: "glossary_approval",
							attempt: 1,
							last_seq: 2,
							budget_turns_used: 1,
							budget_tokens_used: 900,
							elapsed_seconds: 5,
							effective_max_turns: 24,
							effective_max_tokens: 300_000,
							effective_timeout_seconds: 600,
							policy: "balanced",
							pending_questions: [
								{
									question_id: "glossary_approval",
									title: "Approve Glossary Patch",
									concept_name: "Domain Glossary",
									prompt: "Review patch",
									impact_if_locked: "Blocks Phase B",
									sample_rows: [],
								},
							],
						},
			]);
		}
		if (path === `/api/v1/projects/${pid}/runs/run4-resumed`) {
			return json({
				run_id: "run4-resumed",
				project_id: pid,
				step: "step4",
				status: "COMPLETED",
				phase: "review_commit",
				attempt: 1,
				last_seq: 4,
				budget_turns_used: 4,
				budget_tokens_used: 3200,
				elapsed_seconds: 12,
				effective_max_turns: 24,
				effective_max_tokens: 300_000,
				effective_timeout_seconds: 600,
				policy: "balanced",
				pending_questions: [],
			});
		}
		if (path === `/api/v1/projects/${pid}/runs/run4-resumed/logs`) {
			return json({ events: [], next_since_seq: null });
		}
		if (path === `/api/v1/projects/${pid}/runs/run4-resumed/events`) {
			const doneEv = {
				run_id: "run4-resumed",
				seq: 4,
				step: "step4",
				event_type: "RUN_COMPLETED",
				ts: "2026-12-01T00:01:00Z",
				payload: { status: "COMPLETED" },
			};
			return route.fulfill({
				status: 200,
				contentType: "text/event-stream",
				body: `id: 4\nevent: RUN_COMPLETED\ndata: ${JSON.stringify(doneEv)}\n\n`,
			});
		}
		if (path === `/api/v1/projects/${pid}/ontology/glossary`) {
			return json(
				glossaryApproved
					? {
							status: "ACTIVE",
							provenance: "local_steward_pinned",
							active_sha256: "sha-gl-w2",
							active_yaml: patchMergedYaml,
							freshness,
						}
					: {
							status: "DRAFT_PENDING",
							provenance: "local_steward_pinned",
							active_sha256: "sha-gl-w1",
							draft_kind: "patch",
							draft_sha256: "sha-patch-w2",
							draft_merged_preview_yaml: patchMergedYaml,
							patch_operations: [
								{
									op: "add_term",
									term_id: "Custodian",
									term_spec: {
										label: "Custodian",
										definition: "Safekeeping sub-custodian bank",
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
							],
							freshness,
						},
			);
		}
		if (
			path === `/api/v1/projects/${pid}/ontology/glossary/approve` &&
			req.method() === "POST"
		) {
			captured.approveBody = JSON.parse(req.postData() ?? "{}") as Record<
				string,
				unknown
			>;
			glossaryApproved = true;
			return json({
				pinned_revision: {
					revision_id: "gl-rev-w2",
					sha256: "sha-gl-w2",
					pinned_at: "2026-12-01T00:00:30Z",
					approved_by: "steward",
					provenance: "local_steward_pinned",
				},
				resumed_run_id: "run4-resumed",
			});
		}
		if (path === `/api/v1/projects/${pid}/ontology/concepts`) {
			const layer = u.searchParams.get("layer") ?? "committed";
			const items = [
				{
					concept_uri: "urn:opendv:custody_ops:Account",
					concept_name: "Account",
					key_tier: "TIER_2_ENTERPRISE_SOR",
					grounding_source: "glossary",
					cluster: "Core",
					attr_count: 1,
					rel_count: 0,
					binding_count: 1,
					is_locked: false,
					layer: "committed",
					has_staged_updates: false,
					candidate_ids: [],
					source_origin: "structured",
				},
				...(committed
					? []
					: [
							{
								concept_uri: "urn:opendv:custody_ops:Settlement",
								concept_name: "Settlement",
								key_tier: "TIER_2_ENTERPRISE_SOR",
								grounding_source: "glossary",
								cluster: "Core",
								attr_count: 1,
								rel_count: 0,
								binding_count: 1,
								is_locked: false,
								layer: "staged",
								has_staged_updates: false,
								candidate_ids: ["cand-settle"],
								confidence_tier: "HIGH_CONFIDENCE",
								source_origin: "structured",
							},
						]),
			];
			const filtered =
				layer === "staged" ? items.filter((i) => i.layer === "staged") : items;
			return json({
				items: filtered,
				page: {
					limit: 50,
					offset: 0,
					total: filtered.length,
					has_more: false,
					facets: { cluster: { Core: filtered.length } },
				},
				freshness,
			});
		}
		if (path.startsWith(`/api/v1/projects/${pid}/ontology/concepts/`)) {
			const isSettlement = path.includes("Settlement");
			const uri = isSettlement
				? "urn:opendv:custody_ops:Settlement"
				: "urn:opendv:custody_ops:Account";
			const name = isSettlement ? "Settlement" : "Account";
			return json({
				summary: {
					concept_uri: uri,
					concept_name: name,
					key_tier: "TIER_2_ENTERPRISE_SOR",
					grounding_source: "glossary",
					cluster: "Core",
					attr_count: 1,
					rel_count: 0,
					binding_count: 1,
					is_locked: false,
					layer: isSettlement ? "staged" : "committed",
					has_staged_updates: false,
					candidate_ids: isSettlement ? ["cand-settle"] : [],
					source_origin: "structured",
				},
				description: `${name} custody definition`,
				synonyms: [],
				attributes: isSettlement
					? [
							{
								name: "settlement_dt",
								logical_type: "DATE",
								is_business_key: true,
								is_pii: false,
								nullable: false,
								description: "Trade settlement value date",
								origin: "staged",
							},
						]
					: [
							{
								name: "acct_id",
								logical_type: "STRING",
								is_business_key: true,
								is_pii: false,
								nullable: false,
								description: "Custody account identifier",
								origin: "committed",
							},
						],
				relationships: [],
				table_bindings: isSettlement
					? [
							{
								source_id: "src-1",
								table_id: "positions",
								col_name: "settle_dt",
								attribute_name: "settlement_dt",
								match_confidence: "exact_column",
							},
						]
					: [
							{
								source_id: "src-1",
								table_id: "positions",
								col_name: "acct_id",
								attribute_name: "acct_id",
								match_confidence: "exact_column",
							},
						],
				document_citations: [],
				neighbor_uris: [],
				scoped_yaml: `concept_name: ${name}\nconcept_uri: ${uri}\n`,
				candidate_ids: isSettlement ? ["cand-settle"] : [],
				staged_ops: isSettlement
					? [
							{
								op_type: "AddConcept",
								concept_uri: uri,
								concept_name: "Settlement",
								description: "Settlement custody definition",
								key_authority_tier: "TIER_2_ENTERPRISE_SOR",
								rationale: "Staged extraction",
							},
						]
					: [],
				has_staged_updates: false,
				freshness,
			});
		}
		if (path === `/api/v1/projects/${pid}/ontology`) {
			return json({
				ontology: {
					ontology_version: "1.0.0",
					domain_namespace: "custody_ops",
					concepts: [],
					relationships: [],
					enumerations: [],
				},
				staged_candidates: committed
					? []
					: [
							{
								candidate_id: "cand-settle",
								concept_uri: "urn:opendv:custody_ops:Settlement",
								concept_name: "Settlement",
								grounding_path: "PATH_B1",
								status: "STAGED",
								staged_ops: [
									{
										op_type: "AddConcept",
										concept_uri: "urn:opendv:custody_ops:Settlement",
										concept_name: "Settlement",
										description: "Settlement custody definition",
										key_authority_tier: "TIER_2_ENTERPRISE_SOR",
										rationale: "Staged extraction",
									},
								],
								table_bindings: [
									{
										source_id: "src-1",
										table_id: "positions",
										col_name: "settle_dt",
										attribute_name: "settlement_dt",
									},
								],
							},
						],
				ontology_proposals: [],
				evolution_locks: null,
			});
		}
		if (path === `/api/v1/projects/${pid}/ontology/accountability`) {
			return json({
				total_columns: 3,
				mapped_count: 1,
				confirmed_exclusion_count: 0,
				suggested_exclusion_count: 1,
				unmapped_count: 1,
				commit_allowed: false,
				entries: [
					{
						source_id: "src-1",
						table_id: "positions",
						col_name: "acct_id",
						state: "MAPPED",
						mapped_concept_uris: ["urn:opendv:custody_ops:Account"],
					},
					{
						source_id: "src-1",
						table_id: "positions",
						col_name: "settle_dt",
						state: "UNMAPPED",
					},
					{
						source_id: "src-1",
						table_id: "positions",
						col_name: "etl_batch_id",
						state: "SUGGESTED_EXCLUSION",
						suggested_category: "system_audit_metadata",
						suggested_rationale:
							"Ingestion batch identifier excluded from ontology.",
					},
				],
				freshness,
			});
		}
		if (
			path === `/api/v1/projects/${pid}/ontology/validate` &&
			req.method() === "POST"
		) {
			return json({ valid: true, diagnostics: [], proposed_bump: null });
		}
		if (
			path === `/api/v1/projects/${pid}/ontology/commit` &&
			req.method() === "POST"
		) {
			captured.commitBody = JSON.parse(req.postData() ?? "{}") as Record<
				string,
				unknown
			>;
			committed = true;
			return json({
				revision_id: "ont-1.1.0",
				ontology_version: "1.1.0",
				committed_at: "2026-12-01T00:02:00Z",
				rationale: "Steward commit",
			});
		}
		return json({});
	});

	try {
		// CUJ 1 & 3: Glossary hold banner -> jump -> split Visual/YAML editor -> approve_patch resume
		await page.goto(`/projects/${pid}/concepts?tab=explorer`);
		await assertLayoutAndA11y(page);
		await expect(page.getByText("Paused for Review").first()).toBeVisible({
			timeout: 15_000,
		});
		await expect(
			page.getByText("Incremental Glossary Update ready for review"),
		).toBeVisible();
		await page
			.getByRole("button", { name: /Review in Draft Glossary & Holds/i })
			.click();

		await expect(
			page.getByRole("button", { name: /Submit Answer/i }),
		).toHaveCount(0);
		await expect(page.getByText("Add Term", { exact: true })).toBeVisible();
		await expect(page.getByText("Add Alias", { exact: true })).toBeVisible();
		await expect(
			page.getByText("Add Allowed Values", { exact: true }),
		).toBeVisible();

		if (viewport.width < 1024) {
			const split = page.locator(".glossary-split");
			await expect(split).toHaveAttribute("data-mobile-view", "visual");
			await expect(
				page.locator('[aria-label="Glossary view switcher"]'),
			).toBeVisible();
			await page
				.getByRole("button", { name: /Line 3/i })
				.first()
				.click();
			await expect(split).toHaveAttribute("data-mobile-view", "yaml");
			await assertYamlCodeEditorVisible(
				page,
				"Draft glossary YAML",
				/Custodian/,
			);
			await page
				.locator('[aria-label="Glossary YAML view switcher"]')
				.getByRole("button", { name: "Visual" })
				.click();
			await expect(split).toHaveAttribute("data-mobile-view", "visual");
		} else {
			await assertYamlCodeEditorVisible(
				page,
				"Draft glossary YAML",
				/Custodian/,
			);
		}
		await assertLayoutAndA11y(page);

		await page.getByRole("button", { name: "Approve & Pin Glossary" }).click();
		await expect(page.getByText(/STEP4 · COMPLETED/i)).toBeVisible({
			timeout: 15_000,
		});
		expect(captured.approveBody).toMatchObject({
			approve_patch: true,
			draft_yaml: null,
		});

		// CUJ 2: layer="all" Explorer + YAML Slice + Extracted Evidence tree Concept->Attributes
		await page.getByRole("tab", { name: "Ontology Explorer" }).click();
		await expect(page.getByText("Settlement").first()).toBeVisible({
			timeout: 10_000,
		});
		expect(
			guard.requests.some((r) =>
				/\/ontology\/concepts\?.*layer=all/.test(r.url),
			),
		).toBe(true);
		await expect(
			page.getByText("Committed", { exact: true }).first(),
		).toBeVisible();
		await expect(
			page.getByText("Staged", { exact: true }).first(),
		).toBeVisible();

		await page.getByRole("tab", { name: "YAML Slice" }).click();
		await assertYamlCodeEditorVisible(
			page,
			"Concept YAML slice",
			/concept_name:/,
		);

		await page.getByRole("tab", { name: "Extracted Evidence" }).click();
		await page.getByRole("button", { name: "Expand Settlement" }).click();
		const attrBtn = page.getByRole("button", { name: /settlement_dt/i });
		await expect(attrBtn).toBeVisible();
		await attrBtn.click();
		await expect(page.getByText("Settlement · settlement_dt")).toBeVisible();
		await expect(
			page.getByText("positions.settle_dt → settlement_dt"),
		).toBeVisible();
		await expect(page.getByText("Verbatim Quoted Passages")).toHaveCount(0);

		await page.getByRole("button", { name: "Accept", exact: true }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).toBeVisible();

		// CUJ 4: Column Coverage slide-over drawer confirmation & Validate & Save
		await page.getByRole("button", { name: /Column Coverage/i }).click();
		const accDlg = page.locator("dialog[open]");
		await expect(accDlg).toBeVisible();
		await expect(
			accDlg.getByText("Pending Your Confirmation (1)"),
		).toBeVisible();
		await accDlg
			.getByRole("button", { name: "Confirm Selected Exclusions (1)" })
			.click();
		await expect(accDlg.getByText("Confirmed Exclusions (1)")).toBeVisible();
		await expect(accDlg.getByText("Ready to validate and save.")).toBeVisible();
		await accDlg.getByRole("button", { name: "Close" }).click();

		await page.getByRole("button", { name: "Validate & Save" }).click();
		await expect(page.getByText(/unsaved edit\(s\)/i)).not.toBeVisible({
			timeout: 10_000,
		});
		expect(
			(captured.commitBody?.confirmed_exclusions as unknown[] | undefined)
				?.length,
		).toBe(1);
		await assertLayoutAndA11y(page);
		guard.assertClean(false);
	} finally {
		await page.unroute("**/api/v1/**");
	}
}

test.describe("Open-DV V2 Redesigned Workbench 3-Viewport E2E", () => {
	test("1440x920 lifecycle: Landing, Hub, Stages 1-4, Strategy, Sample-Row Proof, /guide, Legacy Redirects, Runs & Settings", async ({
		page,
	}, testInfo) => {
		test.setTimeout(180_000);
		await page.setViewportSize({ width: 1440, height: 920 });
		const guard = attachGuards(page);

		// 1. Landing & Validation + Native <dialog> Create / Delete
		await page.goto("/");
		await expect(
			page.getByRole("heading", { name: /Open-DV Data Vault Workbench/i }),
		).toBeVisible();
		await expect(
			page.getByRole("banner").getByText("Genesis v0.0.0"),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		await page.getByRole("button", { name: "+ New Project" }).click();
		const createDlg = page.locator("dialog[open]");
		await expect(createDlg).toBeVisible();
		await createDlg.getByLabel("Project ID").fill("INVALID ID!");
		await createDlg.getByRole("button", { name: "Create Project" }).click();
		await expect(
			page.getByRole("alert").getByText(/lowercase|a-z|invalid/i),
		).toBeVisible();

		await createDlg.getByLabel("Project ID").fill("am-disp");
		await createDlg.getByLabel("Domain Namespace").fill("asset_management");
		await createDlg.getByRole("button", { name: "Create Project" }).click();
		// Brand-new project navigates straight to Stage 1 Setup & Data
		await expect(
			page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }),
		).toBeVisible({ timeout: 15_000 });

		// Return to Landing to delete disposable project and create main project
		await page.goto("/");
		await page.getByLabel("Search projects").fill("am-disp");
		await expect(page.locator("main").getByText("am-disp")).toBeVisible();
		await page.getByRole("button", { name: "Delete", exact: true }).click();
		await page
			.locator("dialog[open]")
			.getByRole("button", { name: "Confirm Delete" })
			.click();
		await expect(page.locator("dialog[open]")).not.toBeVisible();
		await expect(page.locator("main article").getByText("am-disp")).toHaveCount(
			0,
		);

		await page.getByRole("button", { name: "+ New Project" }).click();
		const dlg2 = page.locator("dialog[open]");
		await dlg2.getByLabel("Project ID").fill("am-ibor-w1");
		await dlg2.getByLabel("Domain Namespace").fill("asset_management");
		await dlg2.getByLabel("Domain Mode").selectOption("fibo");
		await dlg2.getByRole("button", { name: "Create Project" }).click();
		await expect(
			page.getByRole("heading", { name: /Stage 1 · Setup & Data/i }),
		).toBeVisible({ timeout: 15_000 });
		await shot(page, testInfo, "01_stage1_setup.png");

		// 2. Stage 1: Zero eager /ontology or /vault/ir probes, attach 3 sources, paginated catalog + hints
		const stage1Probes = guard.requests.filter((r) =>
			/\/(ontology|vault\/ir)(\?|$)/.test(r.url),
		);
		expect(
			stage1Probes,
			"no eager full-ontology or vault-ir on Stage 1",
		).toEqual([]);

		await attachPathSource(
			page,
			"sqlite",
			"public_am/am_sec_treasury_ibor.sqlite",
		);
		await attachPathSource(
			page,
			"parquet",
			"public_am/am_esg_stewardship_proxy.parquet",
		);
		await page.getByRole("button", { name: "Upload Files" }).click();
		await page
			.getByLabel("Upload source files")
			.setInputFiles(join(publicAmDir, "am_stewardship_domain_notes.md"));
		await expect(
			page.locator("main .pill").getByText("1 file selected"),
		).toBeVisible();
		await page.getByRole("button", { name: "Upload & Profile" }).click();

		const jobQueue = page.getByRole("region", {
			name: "Stage 1 upload and OCR job queue",
		});
		const uploadJob = jobQueue
			.locator("article")
			.filter({ hasText: "am_stewardship_domain_notes.md" })
			.first();
		await expect(uploadJob).toBeVisible({ timeout: 15_000 });
		await expect(
			uploadJob.locator(".pill", { hasText: "COMPLETED" }),
		).toBeVisible({ timeout: 20_000 });

		const evidenceBrowser = page.locator("section.panel").filter({
			has: page.getByRole("tablist", { name: "Evidence browser" }),
		});
		await expect(
			page.getByRole("tab", { name: "Catalog (7 tables · 1 docs)" }),
		).toBeVisible({ timeout: 15_000 });
		await expect(page.getByRole("tab", { name: "Sources (3)" })).toBeVisible({
			timeout: 15_000,
		});
		await expect(
			evidenceBrowser
				.locator("table")
				.getByText(/am_stewardship_domain_notes\.md/)
				.first(),
		).toBeVisible({ timeout: 15_000 });

		// Verify Sources (3) tab lists all 3 sources, then switch back to Catalog & preview doc + table
		await page.getByRole("tab", { name: "Sources (3)" }).click();
		await expect(
			evidenceBrowser
				.locator("table")
				.getByText("am_sec_treasury_ibor.sqlite")
				.first(),
		).toBeVisible();
		await expect(
			evidenceBrowser
				.locator("table")
				.getByText("am_esg_stewardship_proxy.parquet")
				.first(),
		).toBeVisible();
		await expect(
			evidenceBrowser
				.locator("table")
				.getByText("am_stewardship_domain_notes.md")
				.first(),
		).toBeVisible();

		await page
			.getByRole("tab", { name: "Catalog (7 tables · 1 docs)" })
			.click();
		await expect(
			evidenceBrowser.getByRole("button", {
				name: "am_stewardship_domain_notes.md",
			}),
		).toBeVisible();
		await evidenceBrowser
			.getByRole("button", { name: "am_stewardship_domain_notes.md" })
			.click();
		await expect(
			page.locator("main").getByText(/From: am_stewardship_domain_notes\.md/),
		).toBeVisible();
		await expect(
			page.getByRole("heading", {
				name: /Page Window · am_stewardship_domain_notes\.md/i,
			}),
		).toBeVisible({ timeout: 10_000 });
		await expect(
			page.locator("main").getByText("Asset Management Stewardship").first(),
		).toBeVisible({ timeout: 10_000 });

		await page
			.locator("#hints-box")
			.fill("Use natural SEC CIK and issuer keys.");
		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/projects/am-ibor-w1") &&
					res.request().method() === "PATCH",
			),
			page.getByRole("button", { name: "Save Hints" }).click(),
		]);
		await expect(
			evidenceBrowser.getByRole("button", { name: "holdings_13f" }),
		).toBeVisible();
		await evidenceBrowser.getByRole("button", { name: "holdings_13f" }).click();
		await expect(page.locator("main").getByText(/rows\)/i)).toBeVisible({
			timeout: 10_000,
		});

		// 3. Stage 2: Discovery, Hold answer, OntologyExplorerTab, ExtractedEvidenceTab, AskFIBO & Guide dirty preservation
		await page
			.getByRole("button", { name: "Continue to Business Concepts →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }),
		).toBeVisible();

		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/ontology/construct") &&
					res.request().method() === "POST",
			),
			page.getByRole("button", { name: "Discover Business Concepts" }).click(),
		]);

		// Wait for Hold checkpoint or completion, then answer Clarification Hold if prompted
		await expect(
			page.getByText(/STEP4 · (HOLD_CHECKPOINTED|COMPLETED)/i),
		).toBeVisible({ timeout: 20_000 });
		if (await page.getByText(/STEP4 · HOLD_CHECKPOINTED/i).isVisible()) {
			await page.getByRole("tab", { name: "Draft Glossary & Holds" }).click();
			const submitAns = page.getByRole("button", { name: /Submit Answer/i });
			await expect(submitAns).toBeVisible({ timeout: 10_000 });
			await submitAns.click();
		}
		await expect(page.getByText(/STEP4 · COMPLETED/i)).toBeVisible({
			timeout: 25_000,
		});

		// Stage staged grounded candidates via Extracted Evidence and commit to Graph A
		await page.getByRole("tab", { name: "Extracted Evidence" }).click();
		await expect(page.getByText(/Staged Extraction Inbox/i)).toBeVisible();
		await page.getByRole("button", { name: "Accept All Grounded" }).click();
		await expect(page.getByText(/unsaved edit\(s\)/i)).toBeVisible({
			timeout: 10_000,
		});
		await page.getByRole("button", { name: "Validate & Save" }).click();
		await expect(page.getByText(/unsaved edit\(s\)/i)).not.toBeVisible({
			timeout: 15_000,
		});

		await page.getByRole("tab", { name: "Ontology Explorer" }).click();
		await expect(
			page
				.locator("main")
				.getByText(/InstitutionalFiler|Institutional Filer|Portfolio/i)
				.first(),
		).toBeVisible({ timeout: 25_000 });
		expect(
			guard.requests.some((r) =>
				/\/ontology\/concepts\?.*layer=all/.test(r.url),
			),
		).toBe(true);
		await page.getByRole("tab", { name: "YAML Slice" }).click();
		await assertYamlCodeEditorVisible(
			page,
			"Concept YAML slice",
			/concept_name:/i,
		);
		await page.getByRole("tab", { name: "Overview" }).click();
		await page.getByRole("button", { name: /Column Coverage/i }).click();
		const covDlg = page.locator("dialog[open]");
		await expect(
			covDlg.getByRole("heading", { name: /Column Coverage & Exclusions/i }),
		).toBeVisible();
		await covDlg.getByRole("button", { name: "Close" }).click();
		await shot(page, testInfo, "02_stage2_concepts.png");

		// Test Ask FIBO drawer
		await page.getByRole("button", { name: "Ask FIBO" }).click();
		const fiboDlg = page.locator("dialog[open]");
		await expect(fiboDlg).toBeVisible();
		await fiboDlg.getByLabel("FIBO search query").fill("Financial Security");
		await fiboDlg
			.getByRole("button", { name: "Search FIBO", exact: true })
			.click();
		await expect(
			fiboDlg.getByRole("button", { name: "Copy IRI" }).first(),
		).toBeVisible({
			timeout: 10_000,
		});
		await fiboDlg.getByRole("button", { name: "Close" }).click();

		// Queue an edit op -> verify unsaved state survives SPA navigation to /guide and back via Workspace
		await page.getByRole("tab", { name: "Edit", exact: true }).click();
		await page
			.getByLabel("Concept Description")
			.fill("Refined institutional filer definition for Wave 1.");
		await page.getByRole("button", { name: "Queue Description Edit" }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).toBeVisible();

		await page.getByRole("link", { name: "Guide", exact: true }).click();
		await expect(page).toHaveURL(/\/guide\?tab=intro/);
		await expect(
			page.getByRole("heading", { name: /Open-DV/i }).first(),
		).toBeVisible();
		await page.getByRole("tab", { name: "Technical Whitepaper" }).click();
		await expect(page).toHaveURL(/\/guide\?tab=whitepaper/);
		await shot(page, testInfo, "03_guide_whitepaper.png");

		await page.getByRole("link", { name: "Workspace", exact: true }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).toBeVisible();
		await page.getByRole("button", { name: "Validate & Save" }).click();
		await expect(page.getByText(/1 unsaved edit\(s\)/i)).not.toBeVisible({
			timeout: 15_000,
		});

		// Verify /guide?tab=whitepaper offline cold reload renders diagrams
		await page.goto("/guide?tab=whitepaper");
		await page.reload();
		await expect(page.locator("main svg").first()).toBeVisible();
		await page.goto("/projects/am-ibor-w1/concepts?tab=explorer");
		await expect(
			page.getByRole("heading", { name: /Stage 2 · Business Concepts/i }),
		).toBeVisible();

		// 4. Stage 3: ModelingStrategyDialog, Build Vault, Zone Explorer, Scorecard, Fragility & Sample-Row Proof
		await page
			.getByRole("button", { name: "Continue to Vault Model →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 3 · Vault Model & Proof/i }),
		).toBeVisible();

		await page.getByRole("button", { name: "Modeling Strategies" }).click();
		const stratDlg = page.locator("dialog[open]");
		await expect(stratDlg).toBeVisible();
		await stratDlg.getByRole("button", { name: "Save Strategies" }).click();
		await expect(stratDlg).not.toBeVisible();

		await Promise.all([
			page.waitForResponse(
				(res) =>
					res.url().includes("/runs") && res.request().method() === "POST",
			),
			page.getByRole("button", { name: /^(Build|Rebuild) Vault$/i }).click(),
		]);
		await expect(page.getByText(/STEP6 · COMPLETED/i)).toBeVisible({
			timeout: 25_000,
		});

		await page.getByRole("button", { name: "Z2", exact: true }).click();
		await expect(page.locator("main").getByText(/hub_/i).first()).toBeVisible({
			timeout: 15_000,
		});
		await shot(page, testInfo, "04_stage3_vault.png");

		await page.getByRole("tab", { name: "Rule Scorecard" }).click();
		await expect(
			page.getByRole("button", { name: /Re-Verify/i }),
		).toBeVisible();

		await page
			.getByRole("tab", { name: "Constraint & Limit Fragility" })
			.click();
		await expect(page.getByText(/Tier-A Structural Fragility/i)).toBeVisible();

		await page.getByRole("tab", { name: "Sample-Row Proof" }).click();
		await page.getByRole("button", { name: "Run Sample-Row Proof" }).click();
		await expect(
			page.locator("main").getByText(/COMPUTED|CACHE_HIT/i),
		).toBeVisible({ timeout: 15_000 });

		// 5. Stage 4: Compile Targets, TargetDdlPanel Filter, DuckDB Materialize + SQL Query, Native WaveSealBar
		await page
			.getByRole("button", { name: "Continue to Compile & Export →" })
			.click();
		await expect(
			page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }),
		).toBeVisible();
		await page
			.getByRole("button", { name: /Compile Selected \(duckdb_local\)/i })
			.click();
		await expect(page.getByText(/Generated Files:/i)).toBeVisible({
			timeout: 20_000,
		});
		await page.getByLabel("Filter generated files").fill(".sql");
		await page.getByRole("button", { name: "Materialize Target" }).click();
		await expect(page.getByText(/Loaded \d+ rows/i)).toBeVisible({
			timeout: 25_000,
		});

		const sqlInput = page.getByLabel("DuckDB SQL query");
		await sqlInput.fill(
			"SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw_vault' ORDER BY table_name LIMIT 5",
		);
		await page.getByRole("button", { name: "Run Query" }).click();
		await expect(page.locator("main table tbody tr td").first()).toBeVisible({
			timeout: 10_000,
		});
		await shot(page, testInfo, "05_stage4_export.png");

		// Native <dialog> confirmation on WaveSealBar (zero window.confirm)
		await page.getByRole("button", { name: /Seal Wave \(wave-1\)/i }).click();
		const sealDlg = page.locator("dialog[open]");
		await expect(sealDlg).toBeVisible();
		await sealDlg.getByRole("button", { name: /Confirm Seal/i }).click();
		await expect(page.getByText(/Wave wave-1 sealed/i)).toBeVisible({
			timeout: 10_000,
		});

		// 6. Legacy Route Redirects, Day-2 Hub, Runs & Settings
		await page.goto("/projects/am-ibor-w1/step/5");
		await expect(page).toHaveURL(
			/\/projects\/am-ibor-w1\/concepts\?tab=explorer/,
		);
		await page.goto("/projects/am-ibor-w1/explorer");
		await expect(page).toHaveURL(/\/projects\/am-ibor-w1\/vault\?tab=model/);
		await page.goto("/projects/am-ibor-w1");
		await expect(
			page.getByRole("heading", { name: /Project Hub · am-ibor-w1/i }),
		).toBeVisible();

		await page.getByRole("link", { name: "Runs", exact: true }).click();
		await expect(
			page.getByRole("heading", { name: /Run Explorer/i }),
		).toBeVisible();
		await page.getByRole("link", { name: "Settings", exact: true }).click();
		await expect(
			page.getByRole("heading", { name: /Harness Readiness Diagnostics/i }),
		).toBeVisible();

		guard.assertClean(true);
	});

	test("1024x768 compact desktop viewport preserves Tier-1/Tier-2 navigation & zero overflow", async ({
		page,
	}) => {
		await page.setViewportSize({ width: 1024, height: 768 });
		const guard = attachGuards(page);

		await page.goto("/");
		await assertLayoutAndA11y(page);
		await page
			.getByRole("banner")
			.getByLabel("Project Switcher")
			.selectOption("am-ibor-w1");
		await expect(
			page.getByRole("heading", { name: /Project Hub/i }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		for (const label of [
			/1 Setup & Data/i,
			/2 Business Concepts/i,
			/3 Vault Model & Proof/i,
			/4 Compile & Export/i,
		]) {
			await page.getByRole("link", { name: label }).click();
			await assertLayoutAndA11y(page);
		}
		await page.getByRole("link", { name: "Guide", exact: true }).click();
		await assertLayoutAndA11y(page);
		await page.getByRole("link", { name: "Settings", exact: true }).click();
		await assertLayoutAndA11y(page);

		guard.assertClean(false);
	});

	test("390x844 mobile drawers, touch targets & zero horizontal overflow", async ({
		page,
	}) => {
		await page.setViewportSize({ width: 390, height: 844 });
		const guard = attachGuards(page);

		await page.goto("/projects/am-ibor-w1/setup");
		await expect(
			page.getByRole("button", { name: "Open navigation menu" }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		await page.getByRole("button", { name: "Open navigation menu" }).click();
		const mobileNav = page.locator("#mobile-nav-dialog");
		await expect(mobileNav).toBeVisible();
		await mobileNav.getByRole("link", { name: "Guide" }).click();
		await expect(page).toHaveURL(/\/guide\?tab=intro/);
		await assertLayoutAndA11y(page);

		await page.goto("/projects/am-ibor-w1/concepts");
		await page.getByRole("button", { name: /Stage \d+ of 4/i }).click();
		const stepperDlg = page.locator("#mobile-stepper-dialog");
		await expect(stepperDlg).toBeVisible();
		await stepperDlg.getByRole("link", { name: /4 Compile & Export/i }).click();
		await expect(
			page.getByRole("heading", { name: /Stage 4 · Compile SQL/i }),
		).toBeVisible();
		await assertLayoutAndA11y(page);

		guard.assertClean(false);
	});

	test("Stage 2 CUJ 1-4 across 1440x920, 1024x768 & 390x844: glossary hold banner, split Visual/YAML editor, approve_patch resume, layer=all Explorer, Extracted Evidence tree & Column Coverage gate", async ({
		page,
	}) => {
		for (const vp of [
			{ width: 1440, height: 920 },
			{ width: 1024, height: 768 },
			{ width: 390, height: 844 },
		]) {
			await runStage2Cuj1To4Scenario(page, vp);
		}
	});
});

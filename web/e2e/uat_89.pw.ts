import { mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page, type TestInfo, test } from "@playwright/test";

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

function mkRunStub(
	pid: string,
	step: "step4" | "step6",
	over: Record<string, unknown>,
) {
	return {
		project_id: pid,
		step,
		attempt: 1,
		budget_turns_used: 3,
		budget_tokens_used: 3200,
		elapsed_seconds: 12,
		effective_max_turns: 30,
		effective_max_tokens: 400_000,
		effective_timeout_seconds: 900,
		policy: "balanced",
		pending_questions: [],
		...over,
	};
}

function mkFreshnessStub(
	pid: string,
	wave_id: string,
	vault_ir_rev_id: string | null,
) {
	return {
		project_id: pid,
		wave_id,
		wave_status: "OPEN",
		sources_fingerprint: `fp-${pid}`,
		elapsed_ms: 5,
		is_stale: false,
		stale_reasons: [],
		ontology_rev_id: "ont-1.0.0",
		vault_ir_rev_id,
	};
}

function baseWorkspaceRoutes(
	pid: string,
	o: {
		ns: string;
		mode: string;
		ontRev: string;
		wave: string;
		sealed: string | null;
		ir: string | null;
		freshness: Record<string, unknown>;
	},
): Record<string, unknown> {
	const pfx = `/api/v1/projects/${pid}`;
	const hasVault = Boolean(o.ir);
	return {
		"/api/v1/health": { status: "ok", version: "2.4.0" },
		"/api/v1/settings": JSON.parse(
			'{"schema_version":"2.0","harness_provider":"agy","cegar_policy":"balanced","v7_critic_tier":"FRONTIER_CRITIC","dbt_sql_dialect":"duckdb","secret_backend":"user_state_file","secret_precedence":"store_first","updated_at":"2026-12-01T00:00:00Z"}',
		),
		"/api/v1/agents/readiness": JSON.parse(
			'{"providers":[{"provider":"agy","status":"VERIFIED","credential_source":"cli_login","missing_prereqs":[],"available_models":[]}]}',
		),
		"/api/v1/projects": [
			{
				project_id: pid,
				domain_namespace: o.ns,
				updated_at: "2026-12-01T00:00:00Z",
			},
		],
		[pfx]: {
			project_id: pid,
			domain_namespace: o.ns,
			active_ontology_rev_id: o.ontRev,
			open_wave_id: o.wave,
			latest_sealed_wave_id: o.sealed,
			active_vault_ir_rev_id: o.ir,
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
				domain_mode: o.mode,
				secret_precedence: "store_first",
				proving_sample_rows: 200,
				real_row_proving: true,
			},
		},
		[`${pfx}/sources`]: [],
		[`${pfx}/evidence/documents/map`]: [],
		[`${pfx}/vault/status`]: {
			has_vault_ir: hasVault,
			needs_rebuild: false,
			is_certified: hasVault,
			active_wave_id: o.wave,
			freshness: o.freshness,
		},
	};
}

async function runStage2Cuj1To4Scenario(
	page: Page,
	viewport: { width: number; height: number },
) {
	await page.setViewportSize(viewport);
	const guard = attachGuards(page);

	const pid = "cuj-custody-w2";
	const freshness = mkFreshnessStub(pid, "wave-2", null);
	const mkConcept = (name: string, layer: "committed" | "staged") => ({
		concept_uri: `urn:opendv:custody_ops:${name}`,
		concept_name: name,
		key_tier: "TIER_2_ENTERPRISE_SOR",
		grounding_source: "glossary",
		cluster: "Core",
		attr_count: 1,
		rel_count: 0,
		binding_count: 1,
		is_locked: false,
		layer,
		has_staged_updates: false,
		candidate_ids: layer === "staged" ? ["cand-settle"] : [],
		...(layer === "staged" ? { confidence_tier: "HIGH_CONFIDENCE" } : {}),
		source_origin: "structured",
	});
	const settleOp = {
		op_type: "AddConcept",
		concept_uri: "urn:opendv:custody_ops:Settlement",
		concept_name: "Settlement",
		description: "Settlement custody definition",
		key_authority_tier: "TIER_2_ENTERPRISE_SOR",
		rationale: "Staged extraction",
	};
	const run4Done = mkRunStub(pid, "step4", {
		run_id: "run4-resumed",
		status: "COMPLETED",
		phase: "review_commit",
		last_seq: 4,
	});
	const patchMergedYaml =
		"version: 1\nterms:\n  Custodian:\n    kind: entity\n    label: Custodian\n    definition: Safekeeping sub-custodian bank\n    aliases:\n      - Depositary\n  settlement_status:\n    kind: code\n    label: Settlement Status\n    domain_entity: Custodian\n    allowed_values:\n      - SETTLED\n      - FAILED";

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

		const common = baseWorkspaceRoutes(pid, {
			ns: "custody_ops",
			mode: "arbitrary",
			ontRev: committed ? "ont-1.1.0" : "ont-1.0.0",
			wave: "wave-2",
			sealed: "wave-1",
			ir: null,
			freshness,
		});
		if (path in common) return json(common[path]);
		if (path === `/api/v1/projects/${pid}/runs`) {
			return json([
				glossaryApproved
					? run4Done
					: mkRunStub(pid, "step4", {
							run_id: "run4-hold",
							status: "HOLD_CHECKPOINTED",
							phase: "glossary_approval",
							last_seq: 2,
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
						}),
			]);
		}
		if (path === `/api/v1/projects/${pid}/runs/run4-resumed`) {
			return json(run4Done);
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
							patch_operations: JSON.parse(
								'[{"op":"add_term","term_id":"Custodian","term_spec":{"label":"Custodian","definition":"Safekeeping sub-custodian bank","kind":"entity"}},{"op":"add_alias","term_id":"Custodian","aliases":["Depositary"]},{"op":"add_allowed_values","term_id":"settlement_status","allowed_values":["FAILED"]}]',
							),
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
				pinned_revision: JSON.parse(
					'{"revision_id":"gl-rev-w2","sha256":"sha-gl-w2","pinned_at":"2026-12-01T00:00:30Z","approved_by":"steward","provenance":"local_steward_pinned"}',
				),
				resumed_run_id: "run4-resumed",
			});
		}
		if (path === `/api/v1/projects/${pid}/ontology/concepts`) {
			const layer = u.searchParams.get("layer") ?? "committed";
			const items = [
				mkConcept("Account", "committed"),
				...(committed ? [] : [mkConcept("Settlement", "staged")]),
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
			const isSettle = path.includes("Settlement");
			const name = isSettle ? "Settlement" : "Account";
			const uri = `urn:opendv:custody_ops:${name}`;
			const attr = isSettle ? "settlement_dt" : "acct_id";
			const col = isSettle ? "settle_dt" : "acct_id";
			return json({
				summary: mkConcept(name, isSettle ? "staged" : "committed"),
				description: `${name} custody definition`,
				synonyms: [],
				attributes: [
					{
						name: attr,
						logical_type: isSettle ? "DATE" : "STRING",
						is_business_key: true,
						is_pii: false,
						nullable: false,
						description: `${name} key attribute`,
						origin: isSettle ? "staged" : "committed",
					},
				],
				relationships: [],
				table_bindings: [
					{
						source_id: "src-1",
						table_id: "positions",
						col_name: col,
						attribute_name: attr,
						match_confidence: "exact_column",
					},
				],
				document_citations: [],
				neighbor_uris: [],
				scoped_yaml: `concept_name: ${name}\nconcept_uri: ${uri}\n`,
				candidate_ids: isSettle ? ["cand-settle"] : [],
				staged_ops: isSettle ? [settleOp] : [],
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
								staged_ops: [settleOp],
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
			const reqBody =
				req.method() === "POST"
					? (JSON.parse(req.postData() ?? "{}") as {
							operations?: unknown[];
							confirmed_exclusions?: Array<{ col_name?: string }>;
						})
					: {};
			const exclusions = reqBody.confirmed_exclusions ?? [];
			const ops = reqBody.operations ?? [];
			const hasSettleOp = ops.length > 0;
			const hasExcl = exclusions.some((ex) => ex.col_name === "etl_batch_id");
			const e = (col_name: string, state: string, extra = {}) => ({
				source_id: "src-1",
				table_id: "positions",
				col_name,
				state,
				...extra,
			});
			return json({
				total_columns: 3,
				mapped_count: hasSettleOp ? 2 : 1,
				confirmed_exclusion_count: hasExcl ? 1 : 0,
				suggested_exclusion_count: hasExcl ? 0 : 1,
				unmapped_count: hasSettleOp ? 0 : 1,
				commit_allowed: hasSettleOp && hasExcl,
				entries: [
					e("acct_id", "MAPPED", {
						mapped_concept_uris: ["urn:opendv:custody_ops:Account"],
					}),
					hasSettleOp
						? e("settle_dt", "MAPPED", {
								mapped_concept_uris: ["urn:opendv:custody_ops:Settlement"],
							})
						: e("settle_dt", "UNMAPPED"),
					hasExcl
						? e("etl_batch_id", "CONFIRMED_EXCLUSION", {
								exclusion: {
									source_id: "src-1",
									table_id: "positions",
									col_name: "etl_batch_id",
									category: "system_audit_metadata",
									rationale:
										"Ingestion batch identifier excluded from ontology.",
									confirmed_by: "human",
								},
							})
						: e("etl_batch_id", "SUGGESTED_EXCLUSION", {
								suggested_category: "system_audit_metadata",
								suggested_rationale:
									"Ingestion batch identifier excluded from ontology.",
							}),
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
		await page.getByRole("button", { name: /^Column Coverage/i }).click();
		const accDlg = page.locator("dialog[open]");
		await expect(accDlg).toBeVisible();
		await expect(
			accDlg.getByText("Suggested System Exclusion (1)"),
		).toBeVisible();
		await accDlg
			.getByRole("button", { name: "Confirm Selected Exclusions (1)" })
			.click();
		await expect(accDlg.getByText("Steward Excluded (1)")).toBeVisible();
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
		await page.goto("about:blank");
		await page.unroute("**/api/v1/**");
	}
}

async function runStage3Cuj1To4Scenario(
	page: Page,
	viewport: { width: number; height: number },
) {
	await page.setViewportSize(viewport);
	const guard = attachGuards(page);
	const pid = "cuj-s3-w1";
	const pfx = `/api/v1/projects/${pid}`;
	let phase: "running" | "hold" | "completed" = "running";
	let reloaded = false;
	let eventsCalls = 0;
	let holdAnswers: Record<string, string> | null = null;
	const waivers: Record<string, unknown>[] = [];
	const decisions: Record<string, unknown>[] = [];
	const fresh = () =>
		mkFreshnessStub(pid, "wave-1", phase === "completed" ? "ir-s3-w1" : null);
	const run = () =>
		mkRunStub(pid, "step6", {
			run_id: "run6-s3",
			status:
				phase === "running"
					? "RUNNING"
					: phase === "hold"
						? "HOLD_CHECKPOINTED"
						: "COMPLETED",
			phase:
				phase === "running" ? "S6-02" : phase === "hold" ? "S6-05" : "S6-07",
			attempt: phase === "running" ? 1 : 2,
			last_seq: phase === "running" ? 2 : phase === "hold" ? 4 : 6,
		});
	const ev = (seq: number, event_type: string, payload: unknown) => ({
		run_id: "run6-s3",
		seq,
		step: "step6",
		event_type,
		ts: "2026-12-01T00:00:05Z",
		payload,
	});
	const prog = JSON.parse(
		'{"phase":"synthesis","stage_id":"S6-02","stage":"Synthesizing (Attempt 1)","attempt":1,"max_attempts":4,"item_kind":"shard","item_label":"Shard 1","completed":1,"total":2,"energy_e":8,"v1_v6_fail_count":1,"v6b_fail_count":1,"hub_count":1,"link_count":0,"sat_count":1,"turns_used":2,"tokens_used":4800,"recent_items":["Draft Z0-Z4"],"refresh_preview":true}',
	) as Record<string, unknown>;
	const pageMeta = (total: number) => ({
		total,
		limit: 50,
		offset: 0,
		has_more: false,
	});
	const ent = (entity_name: string, zone: string, dv_role: string) => ({
		entity_name,
		zone,
		dv_role,
		col_count: 3,
		is_pii: false,
		is_planned_concept: false,
		plain_summary: zone,
		parent_or_hub: null,
		wave_tag: null,
	});
	const s3Preview = {
		run_id: "run6-s3",
		attempt: 1,
		max_attempts: 4,
		is_preview: true,
		is_certified: false,
		energy_e: 8,
		v1_v6_fail_count: 1,
		v6b_fail_count: 1,
		zone_counts: { Z0: 1, Z1: 1, Z2: 1, Z3: 1, Z4: 1 },
		entities: (
			[
				["brz_acct", "Z0", "bronze"],
				["stg_acct", "Z1", "staging"],
				["hub_acct", "Z2", "hub"],
				["pit_acct", "Z3", "pit"],
				["mart_acct", "Z4", "mart_view"],
			] as const
		).map(([n, z, r]) => ent(n, z, r)),
		page: pageMeta(5),
		lineage: JSON.parse(
			'{"focus_entity":"hub_acct","total_nodes":2,"truncated":false,"nodes":[{"node_id":"src:acct","label":"src_acct","layer":"Z0","dv_role":"bronze","is_focus":false},{"node_id":"dv:hub_acct","label":"hub_acct","layer":"Z2","dv_role":"hub","is_focus":true}],"edges":[{"edge_id":"e1","source_node_id":"src:acct","target_node_id":"dv:hub_acct","match_confidence":"exact_column"}]}',
		),
	};
	const s3GuidedView = JSON.parse(
		'{"headline":"Review Vault Choices","milestone_index":2,"steps_summary":["1. Scope","2. Review"],"ontology_rev_id":"ont-1.0.0","policy":"balanced","step4_run_id":null,"entities":[],"explainers":{},"decision_cards":[{"card_id":"hq-1","source_step":"step6_hold","source_agent":"ship-vault","title":"Confirm Account BK","plain_summary":"Key scope","why_it_matters":"No collision","lock_in_option_label":"Global","flexible_option_label":"Scoped","recommended_option_id":"opt-a","is_non_waivable_conflict":false,"sample_evidence":[],"options":[{"option_id":"opt-a","label":"Scoped","description":"Per source","implications":"Safe"}]},{"card_id":"hq-2","source_step":"step6_hold","source_agent":"dv-semantic-critic","title":"Confirm Link Key","plain_summary":"Link hub","why_it_matters":"ESAT","lock_in_option_label":"Fixed","flexible_option_label":"Adaptive","recommended_option_id":"","is_non_waivable_conflict":false,"sample_evidence":[],"options":[{"option_id":"opt-b","label":"Account Hub","description":"By account","implications":"Low churn"}]},{"card_id":"v2-conf","source_step":"step6_v6b","source_agent":"verifier","title":"Structural BK Conflict","plain_summary":"V2 fail","why_it_matters":"Blocks","lock_in_option_label":"Blocked","flexible_option_label":"Revise","recommended_option_id":"","is_non_waivable_conflict":true,"conflicting_decision_ids":["dec-1"],"technical_details":{"rule_id":"DV-COL-007"},"sample_evidence":[],"options":[]},{"card_id":"v6b-conf","source_step":"step6_v6b","source_agent":"v6b","title":"Satellite Split Advisory","plain_summary":"V6b advisory","why_it_matters":"Split","lock_in_option_label":"Waive","flexible_option_label":"Refactor","recommended_option_id":"refactor","is_non_waivable_conflict":false,"conflicting_decision_ids":["dec-2"],"sample_evidence":[],"options":[]}],"v6b_waiver_targets":{"v6b-conf":{"waiver_id":"w-ap5","rule_id":"DV-AP-005","entity_name":"sat_acct"}},"readiness_brief":{"wave_number":1,"certification_label":"UNCERTIFIED","confidence_summary":"Hold","plain_highlights":[],"watchlist":[],"blocked_reasons":[]},"technical_drawer":{"v7_score":90,"diagnostic_codes":[]}}',
	);
	const s3ScorecardChecks = JSON.parse(
		'[{"rule_id":"DV-COL-007","gate":"V2","severity":"BLOCKER","source_layer":"runtime_sqlite","status":"FAIL","title":"Ambiguous BK","plain_reason":"V2 conflict","waivable":false,"entity_refs":["hub_acct"],"conflicting_decision_ids":["dec-1"]},{"rule_id":"DV-AP-005","gate":"V6b","severity":"WARNING","source_layer":"runtime_sqlite","status":"FAIL","title":"Volatile Sat","plain_reason":"V6b advisory","waivable":true,"entity_refs":["sat_acct"],"conflicting_decision_ids":["dec-2"]}]',
	);

	await page.route("**/api/v1/**", async (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const json = (b: unknown) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify(b),
			});
		if (path === `${pfx}/runs/run6-s3/events`) {
			eventsCalls += 1;
			let e = ev(2, "STAGE_UPDATE", prog);
			if (phase === "completed")
				e = ev(6, "RUN_COMPLETED", { status: "COMPLETED" });
			else if (reloaded && phase === "running") {
				phase = "hold";
				e = ev(4, "HOLD_CHECKPOINTED", { stage_id: "S6-05" });
			}
			return route.fulfill({
				status: 200,
				contentType: "text/event-stream",
				body: `id: ${e.seq}\nevent: ${e.event_type}\ndata: ${JSON.stringify(e)}\n\n`,
			});
		}
		if (path === `${pfx}/runs/run6-s3/decisions` && req.method() === "POST") {
			const { answers } = JSON.parse(req.postData() ?? "{}") as {
				answers: Record<string, string>;
			};
			holdAnswers = answers;
			Object.entries(answers).forEach(([q, o], i) => {
				decisions.push({
					...JSON.parse(
						'{"created_wave_id":"wave-1","origin":"synthesis_interrupt","status":"ACTIVE","scope_entities":["hub_acct"],"scope_tables":[],"scope_concepts":[],"linked_waiver_ids":[],"created_at":"2026-12-01T00:01:00Z","updated_at":"2026-12-01T00:01:00Z"}',
					),
					decision_id: `dec-${i + 1}`,
					dedup_key: `hold:${q}`,
					title: `Hold ${q}`,
					selected_option_id: o,
					selected_option_label: o,
				});
			});
			phase = "completed";
			return json({ ...run(), status: "RUNNING" });
		}
		if (path === `${pfx}/vault/waivers` && req.method() === "POST") {
			waivers.push(
				JSON.parse(req.postData() ?? "{}") as Record<string, unknown>,
			);
			return json({ ok: true });
		}
		const common = baseWorkspaceRoutes(pid, {
			ns: "asset_management",
			mode: "fibo",
			ontRev: "ont-1.0.0",
			wave: "wave-1",
			sealed: null,
			ir: phase === "completed" ? "ir-s3-w1" : null,
			freshness: fresh(),
		});
		if (path in common) return json(common[path]);
		const routes: Record<string, unknown> = {
			[`${pfx}/runs`]: [run()],
			[`${pfx}/runs/run6-s3`]: run(),
			[`${pfx}/runs/run6-s3/logs`]: {
				events: [ev(1, "STAGE_UPDATE", prog)],
				next_since_seq: null,
			},
			[`${pfx}/runs/run6-s3/preview`]: s3Preview,
			[`${pfx}/runs/run6-s3/guided-view`]: s3GuidedView,
			[`${pfx}/decisions`]: {
				items: decisions,
				total: decisions.length,
				active_prompt_tokens: decisions.length * 120,
				token_budget_cap: 1500,
				overflow_dropped_count: 0,
			},
			[`${pfx}/vault/scorecard`]: {
				checks: s3ScorecardChecks,
				summary_counts: { PASS: 8, FAIL: 2 },
				page: pageMeta(2),
				freshness: fresh(),
			},
			[`${pfx}/vault/entities`]: {
				items: [ent("hub_acct", "Z2", "hub")],
				page: pageMeta(1),
				freshness: fresh(),
			},
			[`${pfx}/vault/entities/hub_acct`]: {
				...JSON.parse(
					'{"columns":[],"dialect":"duckdb","neighbor_entities":[],"query_hint_sql":"SELECT 1","scoped_ddl":"CREATE TABLE hub_acct ();","scoped_dml":"INSERT INTO hub_acct SELECT 1;","scoped_ir_json":{},"why_plain_english":"Certified hub"}',
				),
				summary: ent("hub_acct", "Z2", "hub"),
				freshness: fresh(),
			},
			[`${pfx}/vault/lineage`]: {
				nodes: [],
				edges: [],
				total_nodes: 0,
				truncated: false,
				freshness: fresh(),
			},
		};
		return json(routes[path] ?? {});
	});

	const assertPreviewVisible = async () => {
		await expect(
			page.getByText(
				"Live Draft Preview · Attempt 1/4 · Uncertified · Read-Only",
			),
		).toBeVisible({ timeout: 15_000 });
		await expect(page.getByText("Attempt 1/4").first()).toBeVisible();
		await expect(page.getByText("brz_acct").first()).toBeVisible();
		await expect(page.getByText("mart_acct").first()).toBeVisible();
		await assertLayoutAndA11y(page);
	};

	try {
		await page.goto(`/projects/${pid}/vault?tab=model`);
		await assertPreviewVisible();

		reloaded = true;
		await page.reload();
		await assertPreviewVisible();
		await expect(
			page.getByText(/STEP6 · (RUNNING|HOLD_CHECKPOINTED)/i),
		).toBeVisible();
		expect(eventsCalls).toBeGreaterThanOrEqual(2);

		const batchBtn = page.getByRole("button", {
			name: /Submit All Choices & Resume/i,
		});
		await expect(batchBtn).toBeVisible({ timeout: 15_000 });
		const v2Card = page
			.locator("article")
			.filter({ hasText: "Structural BK Conflict" });
		await expect(
			v2Card.getByRole("button", { name: /Review & Sign Business Waiver/i }),
		).toHaveCount(0);
		await expect(
			v2Card.getByRole("link", { name: "Revise Decision" }),
		).toHaveAttribute(
			"href",
			`/projects/${pid}/vault?tab=decisions&decision=dec-1`,
		);

		await page
			.locator("article")
			.filter({ hasText: "Satellite Split Advisory" })
			.getByRole("button", { name: /Review & Sign Business Waiver/i })
			.click();
		const dlg = page.locator("dialog[open]");
		await dlg
			.locator("textarea")
			.fill("Intentional co-located satellite per SLA.");
		await dlg.getByRole("button", { name: "Submit Signed Waiver" }).click();
		await expect(dlg).not.toBeVisible();
		expect(waivers[0]).toMatchObject({ linked_decision_ids: ["dec-2"] });

		await batchBtn.click();
		await expect(page.getByText(/STEP6 · COMPLETED/i)).toBeVisible({
			timeout: 15_000,
		});
		expect(holdAnswers).toEqual({ "hq-1": "opt-a", "hq-2": "opt-b" });
		await page.getByRole("tab", { name: "Decisions (2)" }).click();
		await expect(page.getByText("240 / 1,500 tokens")).toBeVisible();
		await expect(page.getByText("Hold hq-1")).toBeVisible();

		await page.getByRole("tab", { name: "Rule Scorecard" }).click();
		const v2Row = page.locator("tbody tr", { hasText: "DV-COL-007" });
		await expect(v2Row.getByRole("button")).toHaveCount(0);
		await expect(
			page
				.locator("tbody tr", { hasText: "DV-AP-005" })
				.getByRole("button", { name: "Linked Waiver" }),
		).toBeVisible();
		await v2Row.getByRole("link", { name: "Revise Decision" }).click();
		await expect(
			page.locator('[data-decision-id="dec-1"]').getByText("Focused"),
		).toBeVisible();
		await assertLayoutAndA11y(page);
		guard.assertClean(false);
	} finally {
		await page.goto("about:blank");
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
		await page.getByRole("button", { name: /^Accept All Ready/i }).click();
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
		await page.getByRole("button", { name: /^Column Coverage/i }).click();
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
		await page
			.locator("main")
			.getByRole("button", { name: /^Institutional Filer\b/i })
			.first()
			.click();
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

		// 4. Stage 3: ModelingStrategyDialog, Build Vault, Zone Explorer, Scorecard, Constraints & Sample Proofs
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

		await page.getByRole("tab", { name: "Model Score" }).click();
		await expect(page.getByText(/6-Pillar Breakdown/i)).toBeVisible();

		await page.getByRole("tab", { name: "Rule Scorecard" }).click();
		await expect(
			page.getByRole("button", { name: /Re-Verify/i }),
		).toBeVisible();

		await page.getByRole("tab", { name: "Lock-In & Constraints" }).click();
		await expect(
			page.getByText(/Lock-In & Structural Constraints/i),
		).toBeVisible();

		await page.getByRole("tab", { name: "Sample Proofs" }).click();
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
		await page
			.getByRole("button", { name: "Materialize Target", exact: true })
			.click();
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

	test("Stage 3 CUJ 1-4 across 1440x920, 1024x768 & 390x844: F5 SSE reconnect, Z0-Z4 read-only preview, batched hold, Decisions (N) & V1-V6/V6b conflict triage", async ({
		page,
	}) => {
		for (const vp of [
			{ width: 1440, height: 920 },
			{ width: 1024, height: 768 },
			{ width: 390, height: 844 },
		]) {
			await runStage3Cuj1To4Scenario(page, vp);
		}
	});
});

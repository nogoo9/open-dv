import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ProblemDetails,
	ProjectInitReq,
	SecretSummary,
	SourceSummary,
	TableIndexPageResp,
	TablePreviewPage,
} from "../api/openapi";
import { HarnessReadinessCard } from "../components/HarnessReadinessCard";
import { RemediationList } from "../components/RemediationList";
import { KNOWN_PROVIDER_SECRET_KEYS } from "../components/SettingsSecretsTab";
import { SourceAttachPanel } from "../components/SourceAttachPanel";
import {
	type RecoveryDialogMode,
	SourceRecoveryDialogs,
} from "../components/SourceRecoveryDialogs";
import { Step3bScanView } from "../components/Step3bScanView";
import { estimateTokenCount, useProjectStore } from "../store/projectStore";

type DomainModeKind = ProjectInitReq["domain_mode"];

const sourceLabel = (s: SourceSummary): string =>
	s.uri_or_filename.split(/[\\/]/).pop() || s.source_id;

const DOMAIN_MODES: readonly [DomainModeKind, string, string][] = [
	[
		"fibo",
		"Financial (FIBO Pack v2)",
		"Ground concepts against the bundled FIBO financial ontology with interactive Ask FIBO Q&A.",
	],
	[
		"glossary",
		"Enterprise Glossary",
		"Run Phase A Steward glossary bootstrap & approval before Phase B concept discovery.",
	],
	[
		"arbitrary",
		"Arbitrary Cold Start",
		"Infer canonical concepts directly from source schemas, comments, and attached documents.",
	],
];

const DOC_KINDS = new Set(["pdf", "markdown", "docx", "domain_note"]);

export function SetupDataPage() {
	const proj = useProjectStore((s) => s.activeProject);
	const settings = useProjectStore((s) => s.settings);
	const settingsDraft = useProjectStore((s) => s.settingsDraft);
	const readiness = useProjectStore((s) => s.readiness);
	const sources = useProjectStore((s) => s.sources);
	const documentMaps = useProjectStore((s) => s.documentMaps);
	const setSources = useProjectStore((s) => s.setSources);
	const setDocumentMaps = useProjectStore((s) => s.setDocumentMaps);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const setSettings = useProjectStore((s) => s.setSettings);
	const setSettingsDraft = useProjectStore((s) => s.setSettingsDraft);
	const fetchReadiness = useProjectStore((s) => s.fetchReadiness);
	const navigate = useProjectStore((s) => s.navigate);
	const announce = useProjectStore((s) => s.announce);

	const pid = proj?.project_id ?? "";
	const [hints, setHints] = useState(
		proj?.settings_snapshot.business_context_hints ?? "",
	);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [savingHints, setSavingHints] = useState(false);

	const [q, setQ] = useState("");
	const [sourceFilter, setSourceFilter] = useState("");
	const [offset, setOffset] = useState(0);
	const [tablesPage, setTablesPage] = useState<TableIndexPageResp | null>(null);

	const [previewKind, setPreviewKind] = useState<"table" | "doc">("table");
	const [selectedTid, setSelectedTid] = useState<string | null>(null);
	const [selectedDid, setSelectedDid] = useState<string | null>(null);
	const selectedTidRef = useRef(selectedTid);
	selectedTidRef.current = selectedTid;
	const selectedDidRef = useRef(selectedDid);
	selectedDidRef.current = selectedDid;
	const [colFilter, setColFilter] = useState("");
	const [tablePreview, setTablePreview] = useState<TablePreviewPage | null>(
		null,
	);

	const [secrets, setSecrets] = useState<SecretSummary[]>([]);
	const [dlgSource, setDlgSource] = useState<SourceSummary | null>(null);
	const [dlgMode, setDlgMode] = useState<RecoveryDialogMode>(null);

	useEffect(() => {
		setHints(proj?.settings_snapshot.business_context_hints ?? "");
	}, [proj?.settings_snapshot.business_context_hints]);

	const refreshSecrets = useCallback(async () => {
		try {
			const list = await api.listSecrets([...KNOWN_PROVIDER_SECRET_KEYS]);
			if (Array.isArray(list)) setSecrets(list);
		} catch {
			/* non-fatal on mount/offline */
		}
	}, []);

	const refreshCatalog = useCallback(async () => {
		if (!pid) return;
		try {
			const [nextProj, nextSrcs, nextDocs, page] = await Promise.all([
				api.getProject(pid),
				api.listSources(pid),
				api.listDocumentMaps(pid),
				api.listTablesIndexPage(pid, {
					q: q.trim() || undefined,
					source_id: sourceFilter || undefined,
					limit: 50,
					offset,
				}),
			]);
			if (nextProj?.project_id && nextProj.settings_snapshot) {
				setActiveProject(nextProj);
			}
			if (Array.isArray(nextSrcs)) setSources(nextSrcs);
			if (Array.isArray(nextDocs)) setDocumentMaps(nextDocs);
			if (page && Array.isArray(page.items)) {
				setTablesPage(page);
				if (!selectedTidRef.current && page.items[0]) {
					setSelectedTid(page.items[0].table_id);
					setPreviewKind("table");
				}
			}
			if (!selectedDidRef.current && Array.isArray(nextDocs) && nextDocs[0]) {
				setSelectedDid(nextDocs[0].doc_id);
			}
		} catch {
			/* non-fatal on mount/offline */
		}
	}, [
		pid,
		q,
		sourceFilter,
		offset,
		setActiveProject,
		setSources,
		setDocumentMaps,
	]);

	useEffect(() => {
		void refreshCatalog().catch(() => undefined);
		void refreshSecrets().catch(() => undefined);
	}, [refreshCatalog, refreshSecrets]);

	useEffect(() => {
		if (!pid || !selectedTid || previewKind !== "table") return;
		const ac = new AbortController();
		void api
			.previewTable(pid, selectedTid, { limit: 25, offset: 0 }, ac.signal)
			.then((data) => {
				if (!ac.signal.aborted) setTablePreview(data);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [pid, selectedTid, previewKind]);

	const saveDomainMode = async (mode: DomainModeKind) => {
		if (!pid) return;
		setProblem(null);
		try {
			const updated = await api.patchProjectSettings(pid, {
				domain_mode: mode,
			});
			setActiveProject(updated);
			announce("polite", `Domain mode set to ${mode}.`);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		}
	};

	const saveHints = async () => {
		if (!pid || savingHints) return;
		setSavingHints(true);
		setProblem(null);
		try {
			const updated = await api.patchProjectSettings(pid, {
				business_context_hints: hints,
			});
			setActiveProject(updated);
			announce("polite", "Saved business context hints.");
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setSavingHints(false);
		}
	};

	const handleSelectProvider = async (
		next: NonNullable<typeof settings>["harness_provider"],
	) => {
		if (!settingsDraft && !settings) return;
		const base = settingsDraft ?? settings;
		if (!base) return;
		const nextDraft = { ...base, harness_provider: next };
		setSettingsDraft(nextDraft, false);
		try {
			const saved = await api.putSettings(nextDraft);
			setSettings(saved);
			setSettingsDraft(saved, false);
			await fetchReadiness();
		} catch (err) {
			setProblem(parseProblemDetails(err));
		}
	};

	const tokenCount = estimateTokenCount(hints);
	const overBudget = tokenCount > 1500;
	const docSources = sources.filter((s) => DOC_KINDS.has(s.kind));
	const visibleCols = useMemo(() => {
		if (!tablePreview) return [];
		const term = colFilter.trim().toLowerCase();
		return tablePreview.columns
			.map((name, idx) => ({ name, idx }))
			.filter((c) => !term || c.name.toLowerCase().includes(term));
	}, [tablePreview, colFilter]);

	if (!proj)
		return <p className="text-muted">Select or create a project first.</p>;

	const draftWs = settingsDraft ?? settings;
	const items = tablesPage?.items ?? [];
	const totalTables = tablesPage?.page?.total ?? 0;

	return (
		<div className="stack-md">
			<div className="row-between">
				<div>
					<h1 className="h1-serif">Stage 1 · Setup & Data</h1>
					<p className="wb-sub">
						Configure AI readiness, choose domain grounding mode, attach
						structured or document sources, and inspect previews.
					</p>
				</div>
				<button
					type="button"
					className="btn btn-primary"
					onClick={() =>
						navigate(`/projects/${encodeURIComponent(pid)}/concepts`)
					}
				>
					Continue to Business Concepts →
				</button>
			</div>

			{problem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
					<RemediationList problem={problem} />
				</div>
			)}

			{draftWs && (
				<HarnessReadinessCard
					collapsible
					draft={draftWs}
					settings={settings}
					readiness={readiness}
					onRefreshSecrets={refreshSecrets}
					onSelectProvider={(p) => void handleSelectProvider(p)}
				/>
			)}

			<section className="panel stack-sm">
				<h2 className="h2-serif">Domain Mode & Business Context</h2>
				<div className="grid-3">
					{DOMAIN_MODES.map(([mode, title, desc]) => {
						const active = proj.settings_snapshot.domain_mode === mode;
						return (
							<button
								key={mode}
								type="button"
								className={
									active ? "card-selected stack-xs" : "card-subtle stack-xs"
								}
								style={{ textAlign: "left" }}
								aria-pressed={active}
								onClick={() => void saveDomainMode(mode)}
							>
								<div className="row-between">
									<strong>{title}</strong>
									<span className={`pill ${active ? "pill-sal" : ""}`}>
										{mode}
									</span>
								</div>
								<span className="text-sm text-muted">{desc}</span>
							</button>
						);
					})}
				</div>

				<div className="field-col">
					<div className="row-between">
						<label htmlFor="hints-box" className="field-label">
							Business Context Hints (PII-checked, fed fenced into Stage 2)
						</label>
						<span className={`pill mono ${overBudget ? "pill-err" : ""}`}>
							{tokenCount} / 1,500 tokens
						</span>
					</div>
					<textarea
						id="hints-box"
						rows={2}
						className="textarea"
						placeholder="Optional domain context (no emails, SSNs, or personal contact strings)..."
						value={hints}
						onChange={(e) => setHints(e.target.value)}
					/>
					<div className="row-end">
						<button
							type="button"
							className="btn btn-sm"
							disabled={savingHints}
							onClick={() => void saveHints()}
						>
							{savingHints ? "Saving..." : "Save Hints"}
						</button>
					</div>
				</div>
			</section>

			<SourceAttachPanel
				projectId={pid}
				onAttached={refreshCatalog}
				onProblem={setProblem}
			/>

			<div className="split-grid">
				<section className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">
							Catalog ({totalTables} tables · {docSources.length} docs)
						</h2>
						<div className="row">
							<input
								type="search"
								className="input"
								style={{ maxWidth: 160 }}
								aria-label="Filter catalog tables"
								placeholder="Search table..."
								value={q}
								onChange={(e) => {
									setOffset(0);
									setQ(e.target.value);
								}}
							/>
							<select
								className="select"
								style={{ maxWidth: 140 }}
								aria-label="Filter by source"
								value={sourceFilter}
								onChange={(e) => {
									setOffset(0);
									setSourceFilter(e.target.value);
								}}
							>
								<option value="">All sources</option>
								{sources.map((s) => (
									<option key={s.source_id} value={s.source_id}>
										{sourceLabel(s)}
									</option>
								))}
							</select>
						</div>
					</div>

					{sources.length > 0 && (
						<div className="row">
							{sources.map((s) => (
								<div
									key={s.source_id}
									className="pill"
									title={`${s.source_id} · ${s.uri_or_filename}`}
								>
									<span className="mono">{sourceLabel(s)}</span>
									<span className="text-muted">({s.kind})</span>
									{s.locked_in_wave && (
										<span className="pill mono">{`LOCK-${s.locked_in_wave}`}</span>
									)}
									<button
										type="button"
										className="btn-ghost text-xs"
										onClick={() => {
											setDlgSource(s);
											setDlgMode("preview");
										}}
									>
										Inspect
									</button>
									<button
										type="button"
										className="btn-ghost text-xs"
										onClick={() => {
											setDlgSource(s);
											setDlgMode("reattach");
										}}
									>
										Edit
									</button>
									<button
										type="button"
										className="btn-ghost text-xs"
										disabled={Boolean(s.locked_in_wave)}
										onClick={() =>
											void api
												.detachSource(pid, s.source_id)
												.then(() => refreshCatalog())
												.catch((err) => setProblem(parseProblemDetails(err)))
										}
									>
										Detach
									</button>
								</div>
							))}
						</div>
					)}

					<div className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									<th>Table</th>
									<th>Cluster</th>
									<th>Cols / PII</th>
									<th>Badge</th>
								</tr>
							</thead>
							<tbody>
								{items.map((t) => (
									<tr
										key={t.table_id}
										style={{
											background:
												previewKind === "table" && selectedTid === t.table_id
													? "var(--surface-soft)"
													: undefined,
										}}
									>
										<td>
											<button
												type="button"
												className="btn btn-sm btn-ghost mono"
												onClick={() => {
													setPreviewKind("table");
													setSelectedTid(t.table_id);
												}}
											>
												{t.table_name}
											</button>
										</td>
										<td className="mono text-sm">{t.cluster_id}</td>
										<td className="mono text-sm">
											{t.col_count} / {t.pii_col_count}
										</td>
										<td>
											<span className="pill">{t.badge}</span>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>

					<div className="row-between">
						<span className="text-sm text-muted">
							Showing {items.length ? offset + 1 : 0}–{offset + items.length} of{" "}
							{totalTables}
						</span>
						<div className="row">
							<button
								type="button"
								className="btn btn-sm"
								disabled={offset === 0}
								onClick={() => setOffset(Math.max(0, offset - 50))}
							>
								Prev
							</button>
							<button
								type="button"
								className="btn btn-sm"
								disabled={!tablesPage?.page.has_more}
								onClick={() => setOffset(offset + 50)}
							>
								Next
							</button>
						</div>
					</div>
				</section>

				<section className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">Source & Document Preview</h2>
						<div className="row" role="tablist" aria-label="Preview type">
							<button
								type="button"
								role="tab"
								aria-selected={previewKind === "table"}
								className={`btn btn-sm ${previewKind === "table" ? "btn-primary" : ""}`}
								onClick={() => setPreviewKind("table")}
							>
								Table Rows
							</button>
							<button
								type="button"
								role="tab"
								aria-selected={previewKind === "doc"}
								className={`btn btn-sm ${previewKind === "doc" ? "btn-primary" : ""}`}
								onClick={() => setPreviewKind("doc")}
							>
								Documents ({documentMaps.length})
							</button>
						</div>
					</div>

					{previewKind === "table" ? (
						tablePreview ? (
							<div className="stack-sm">
								<div className="row-between">
									<span className="mono text-sm">
										{tablePreview.table_id} ({tablePreview.total_rows} rows)
									</span>
									<input
										type="search"
										className="input"
										style={{ maxWidth: 180 }}
										aria-label="Filter columns"
										placeholder="Filter columns..."
										value={colFilter}
										onChange={(e) => setColFilter(e.target.value)}
									/>
								</div>
								<div className="table-scroll-region">
									<table className="responsive-table">
										<thead>
											<tr>
												{visibleCols.map((c) => (
													<th key={c.name} className="mono">
														{c.name}
													</th>
												))}
											</tr>
										</thead>
										<tbody>
											{tablePreview.rows.map((row, ri) => (
												<tr key={`${tablePreview.table_id}-r-${ri}`}>
													{visibleCols.map((c) => (
														<td key={`${ri}-${c.name}`} className="mono">
															{row[c.idx] ?? "NULL"}
														</td>
													))}
												</tr>
											))}
										</tbody>
									</table>
								</div>
							</div>
						) : (
							<p className="text-sm text-muted">
								Select a table from the catalog to preview masked sample rows.
							</p>
						)
					) : documentMaps.length === 0 ? (
						<p className="text-sm text-muted">No documents attached yet.</p>
					) : (
						<div className="stack-sm">
							<select
								className="select mono"
								aria-label="Select document to preview"
								value={selectedDid ?? documentMaps[0]?.doc_id ?? ""}
								onChange={(e) => setSelectedDid(e.target.value)}
							>
								{documentMaps.map((d) => (
									<option key={d.doc_id} value={d.doc_id}>
										{d.filename} ({d.format} · {d.page_count}p)
									</option>
								))}
							</select>
							<Step3bScanView
								inline
								projectId={pid}
								selectedDocId={selectedDid ?? documentMaps[0]?.doc_id ?? null}
								setProblem={setProblem}
							/>
						</div>
					)}
				</section>
			</div>

			<SourceRecoveryDialogs
				projectId={pid}
				source={dlgSource}
				mode={dlgMode}
				documentMaps={documentMaps}
				connectionProfiles={{}}
				secrets={secrets}
				onClose={() => {
					setDlgSource(null);
					setDlgMode(null);
				}}
				onUpdated={refreshCatalog}
			/>
		</div>
	);
}

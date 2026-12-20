import {
	useCallback,
	useEffect,
	useId,
	useMemo,
	useRef,
	useState,
} from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	CatalogCounts,
	CatalogEntry,
	ProblemDetails,
	ProjectInitReq,
	SecretSummary,
	SourceSummary,
} from "../api/openapi";
import { HarnessReadinessCard } from "../components/HarnessReadinessCard";
import { RemediationList } from "../components/RemediationList";
import { KNOWN_PROVIDER_SECRET_KEYS } from "../components/SettingsSecretsTab";
import { SourceAttachPanel } from "../components/SourceAttachPanel";
import {
	type RecoveryDialogMode,
	SourceRecoveryDialogs,
} from "../components/SourceRecoveryDialogs";
import { Stage1CatalogTab } from "../components/Stage1CatalogTab";
import { Stage1JobQueuePanel } from "../components/Stage1JobQueuePanel";
import { Stage1PreviewPanel } from "../components/Stage1PreviewPanel";
import { Stage1SourcesTab } from "../components/Stage1SourcesTab";
import { TermHint } from "../components/TermHint";
import {
	estimateTokenCount,
	parseAppRoute,
	useProjectStore,
} from "../store/projectStore";

type DomainModeKind = ProjectInitReq["domain_mode"];
type LeftTabKind = "catalog" | "sources";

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
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const settings = useProjectStore((s) => s.settings);
	const settingsDraft = useProjectStore((s) => s.settingsDraft);
	const readiness = useProjectStore((s) => s.readiness);
	const parsingCapabilities = useProjectStore((s) => s.parsingCapabilities);
	const stage1CatalogRefreshTick = useProjectStore(
		(s) => s.stage1CatalogRefreshTick,
	);
	const sources = useProjectStore((s) => s.sources);
	const documentMaps = useProjectStore((s) => s.documentMaps);
	const setSources = useProjectStore((s) => s.setSources);
	const setDocumentMaps = useProjectStore((s) => s.setDocumentMaps);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const setSettings = useProjectStore((s) => s.setSettings);
	const setSettingsDraft = useProjectStore((s) => s.setSettingsDraft);
	const fetchReadiness = useProjectStore((s) => s.fetchReadiness);
	const startStage1Sse = useProjectStore((s) => s.startStage1Sse);
	const navigate = useProjectStore((s) => s.navigate);
	const announce = useProjectStore((s) => s.announce);

	const pid = proj?.project_id ?? "";
	const latestPidRef = useRef(pid);
	latestPidRef.current = pid;
	const locked = Boolean(proj?.has_active_lease);
	const route = parseAppRoute(
		new URL(currentUrl, "http://localhost").pathname,
		new URL(currentUrl, "http://localhost").search,
	);
	const tabParam = route.query.get("tab");
	const docParam = route.query.get("doc");

	const [hints, setHints] = useState(
		proj?.settings_snapshot.business_context_hints ?? "",
	);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [savingHints, setSavingHints] = useState(false);
	const [savingAutoOcr, setSavingAutoOcr] = useState(false);
	const [autoOcrConfirmOpen, setAutoOcrConfirmOpen] = useState(false);

	const [leftTab, setLeftTab] = useState<LeftTabKind>("catalog");
	const [selectedEntry, setSelectedEntry] = useState<CatalogEntry | null>(null);
	const [catalogCounts, setCatalogCounts] = useState<CatalogCounts>({
		total_tables: 0,
		total_docs: 0,
		needs_ocr_docs: 0,
	});

	const [secrets, setSecrets] = useState<SecretSummary[]>([]);
	const [dlgSource, setDlgSource] = useState<SourceSummary | null>(null);
	const [dlgMode, setDlgMode] = useState<RecoveryDialogMode>(null);

	const autoDlgRef = useRef<HTMLDialogElement>(null);
	const autoDlgTitleId = useId();

	useEffect(() => {
		const el = autoDlgRef.current;
		if (!el) return;
		if (autoOcrConfirmOpen && !el.open) {
			el.showModal ? el.showModal() : el.setAttribute("open", "");
		} else if (!autoOcrConfirmOpen && el.open) {
			el.close ? el.close() : el.removeAttribute("open");
		}
	}, [autoOcrConfirmOpen]);

	useEffect(() => {
		if (tabParam === "scan" || docParam) {
			setLeftTab("catalog");
		}
	}, [tabParam, docParam]);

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

	const refreshStage1Metadata = useCallback(async () => {
		if (!pid) return;
		try {
			const [nextProj, nextSrcs, nextDocs] = await Promise.all([
				api.getProject(pid),
				api.listSources(pid),
				api.listDocumentMaps(pid),
			]);
			if (latestPidRef.current !== pid) return;
			if (nextProj?.project_id && nextProj.settings_snapshot) {
				setActiveProject(nextProj);
			}
			if (Array.isArray(nextSrcs)) setSources(nextSrcs);
			if (Array.isArray(nextDocs)) setDocumentMaps(nextDocs);
		} catch {
			/* non-fatal on mount/offline */
		}
	}, [pid, setActiveProject, setSources, setDocumentMaps]);

	const refreshStage1Shell = useCallback(async () => {
		if (!pid) return;
		await refreshStage1Metadata();
		useProjectStore.setState((s) => ({
			stage1CatalogRefreshTick: s.stage1CatalogRefreshTick + 1,
		}));
	}, [pid, refreshStage1Metadata]);

	useEffect(() => {
		if (stage1CatalogRefreshTick > 0) {
			void refreshStage1Metadata().catch(() => undefined);
		}
	}, [stage1CatalogRefreshTick, refreshStage1Metadata]);

	useEffect(() => {
		if (pid) startStage1Sse(pid);
	}, [pid, startStage1Sse]);

	useEffect(() => {
		void refreshStage1Shell().catch(() => undefined);
		void refreshSecrets().catch(() => undefined);
	}, [refreshStage1Shell, refreshSecrets]);

	const pendingOcrPageCount = useMemo(() => {
		if (!proj || !proj.open_wave_id) return 0;
		const offlineIds = new Set(
			sources
				.filter((s) => s.status === "METADATA_ONLY_BINARY_ABSENT")
				.map((s) => s.source_id),
		);
		let count = 0;
		for (const dm of documentMaps) {
			if (offlineIds.has(dm.doc_id)) continue;
			const approved = new Set(dm.approved_scan_pages ?? []);
			for (const pg of dm.pages ?? []) {
				if (
					pg.is_scanned_or_low_density &&
					pg.ocr_box_count === 0 &&
					!approved.has(pg.page_number)
				) {
					count += 1;
				}
			}
		}
		return count;
	}, [proj, sources, documentMaps]);

	const applyAutoApproveOcr = async (enabled: boolean) => {
		if (!pid || savingAutoOcr || locked) return;
		setSavingAutoOcr(true);
		setProblem(null);
		try {
			const updated = await api.patchProjectSettings(pid, {
				auto_approve_ocr: enabled,
			});
			setActiveProject(updated);
			if (enabled) startStage1Sse(pid);
			await refreshStage1Shell();
			announce(
				"polite",
				enabled
					? "Auto-approve local OCR enabled."
					: "Auto-approve local OCR disabled.",
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setSavingAutoOcr(false);
		}
	};

	const saveDomainMode = async (mode: DomainModeKind) => {
		if (!pid || locked) return;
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
		if (!pid || savingHints || locked) return;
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

	const detachSource = async (src: SourceSummary) => {
		setProblem(null);
		try {
			await api.detachSource(pid, src.source_id);
			if (selectedEntry?.source_id === src.source_id) {
				setSelectedEntry(null);
			}
			await refreshStage1Shell();
			announce("polite", `Detached source ${src.source_id}.`);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		}
	};

	const tokenCount = estimateTokenCount(hints);
	const overBudget = tokenCount > 1500;
	const docSources = sources.filter((s) => DOC_KINDS.has(s.kind));
	const displayTableCount =
		catalogCounts.total_tables || proj?.table_count || 0;
	const displayDocCount = catalogCounts.total_docs || docSources.length;
	const tesseractUnavailable =
		parsingCapabilities !== null && !parsingCapabilities.pytesseract_available;

	if (!proj)
		return <p className="text-muted">Select or create a project first.</p>;

	const draftWs = settingsDraft ?? settings;

	return (
		<div className="stack-md">
			<div className="row-between">
				<div>
					<h1 className="h1-serif">Stage 1 · Setup &amp; Data</h1>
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

			{locked && (
				<output className="callout-amber">
					<span className="term-label">
						<strong>Project Locked (Active Run):</strong>
						<TermHint term="project_lease" />
					</span>{" "}
					A Stage 2 or Stage 3 run currently holds the project lease. Stage 1
					uploads, detach, and local OCR actions are disabled until the active
					run completes.
				</output>
			)}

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
				<h2 className="h2-serif term-label">
					Domain Mode &amp; Business Context
					<TermHint term="domain_mode" />
				</h2>
				<div className="grid-3">
					{DOMAIN_MODES.map(([mode, title, desc]) => {
						const active = proj.settings_snapshot.domain_mode === mode;
						return (
							<button
								key={mode}
								type="button"
								disabled={locked}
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

				<div
					className="card-subtle row-between"
					style={{ flexWrap: "wrap", gap: 8 }}
				>
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							disabled={locked || tesseractUnavailable || savingAutoOcr}
							checked={Boolean(proj.settings_snapshot.auto_approve_ocr)}
							onChange={(e) => {
								const nextVal = e.target.checked;
								if (nextVal && pendingOcrPageCount > 0) {
									setAutoOcrConfirmOpen(true);
								} else {
									void applyAutoApproveOcr(nextVal);
								}
							}}
						/>
						<span>
							Auto-approve local Tesseract OCR for newly uploaded and{" "}
							<code>OPEN</code>-wave scanned PDFs
						</span>
					</label>
					{tesseractUnavailable ? (
						<span className="pill pill-err text-xs">
							DRIVER_MISSING · Tesseract unavailable
						</span>
					) : (
						<span className="pill text-xs mono">
							Local OCR:{" "}
							{proj.settings_snapshot.auto_approve_ocr ? "Auto" : "Manual"}
						</span>
					)}
				</div>

				<div className="field-col">
					<div className="row-between">
						<span className="term-label">
							<label htmlFor="hints-box" className="field-label">
								Business Context Hints (PII-checked, fed fenced into Stage 2)
							</label>
							<TermHint term="business_context_hints" />
						</span>
						<span className={`pill mono ${overBudget ? "pill-err" : ""}`}>
							{tokenCount} / 1,500 tokens
						</span>
					</div>
					<textarea
						id="hints-box"
						rows={2}
						className="textarea"
						disabled={locked}
						placeholder="Optional domain context (no emails, SSNs, or personal contact strings)..."
						value={hints}
						onChange={(e) => setHints(e.target.value)}
					/>
					<div className="row-end">
						<button
							type="button"
							className="btn btn-sm"
							disabled={locked || savingHints}
							onClick={() => void saveHints()}
						>
							{savingHints ? "Saving..." : "Save Hints"}
						</button>
					</div>
				</div>
			</section>

			<SourceAttachPanel
				projectId={pid}
				disabled={locked}
				onAttached={refreshStage1Shell}
				onProblem={setProblem}
			/>

			<Stage1JobQueuePanel projectId={pid} locked={locked} />

			<div className="split-grid">
				<section className="panel stack-sm">
					<div
						className="tab-strip"
						role="tablist"
						aria-label="Evidence browser"
					>
						<button
							type="button"
							role="tab"
							aria-selected={leftTab === "catalog"}
							className="tab-btn"
							onClick={() => setLeftTab("catalog")}
						>
							Catalog ({displayTableCount} tables · {displayDocCount} docs)
						</button>
						<button
							type="button"
							role="tab"
							aria-selected={leftTab === "sources"}
							className="tab-btn"
							onClick={() => setLeftTab("sources")}
						>
							Sources ({sources.length})
						</button>
					</div>

					{leftTab === "catalog" ? (
						<Stage1CatalogTab
							projectId={pid}
							sources={sources}
							selectedEntry={selectedEntry}
							focusDocId={docParam}
							onSelectEntry={setSelectedEntry}
							onCatalogLoaded={(res) => setCatalogCounts(res.counts)}
							onProblem={setProblem}
						/>
					) : (
						<Stage1SourcesTab
							sources={sources}
							documentMaps={documentMaps}
							locked={locked}
							onInspect={(s) => {
								setDlgSource(s);
								setDlgMode("preview");
							}}
							onEdit={(s) => {
								setDlgSource(s);
								setDlgMode("reattach");
							}}
							onDetach={detachSource}
						/>
					)}
				</section>

				<Stage1PreviewPanel
					projectId={pid}
					selectedEntry={selectedEntry}
					sources={sources}
					documentMaps={documentMaps}
					locked={locked}
					onInspectSource={(s) => {
						setDlgSource(s);
						setDlgMode("preview");
					}}
					onEditSource={(s) => {
						setDlgSource(s);
						setDlgMode("reattach");
					}}
					onDetachSource={detachSource}
					onProblem={setProblem}
				/>
			</div>

			<dialog
				ref={autoDlgRef}
				className="dialog-panel"
				aria-labelledby={autoDlgTitleId}
				onCancel={(e) => {
					e.preventDefault();
					setAutoOcrConfirmOpen(false);
				}}
			>
				<div className="stack-md">
					<h3 id={autoDlgTitleId} className="dialog-title">
						Confirm Auto-Approve Local OCR
					</h3>
					<p className="text-sm">
						Enabling Auto-approve OCR will immediately approve and enqueue local
						Tesseract OCR for <strong>{pendingOcrPageCount}</strong> scanned
						page(s) in the active <code>OPEN</code> wave.
					</p>
					<div className="row-end" style={{ gap: 8 }}>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => setAutoOcrConfirmOpen(false)}
						>
							Cancel
						</button>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							onClick={() => {
								setAutoOcrConfirmOpen(false);
								void applyAutoApproveOcr(true);
							}}
						>
							Approve &amp; Run OCR
						</button>
					</div>
				</div>
			</dialog>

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
				onUpdated={refreshStage1Shell}
			/>
		</div>
	);
}

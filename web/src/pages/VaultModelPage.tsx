import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import {
	CEGAR_POLICY_DEFAULTS,
	type ExplainScopeResp,
	isRunLiveStatus,
	type ProblemDetails,
} from "../api/openapi";
import { ExplainScopePanel } from "../components/ExplainScopePanel";
import { LiveModelingProgressPanel } from "../components/LiveModelingProgressPanel";
import { MilestoneNarratorBar } from "../components/MilestoneNarratorBar";
import { ModelingStrategyDialog } from "../components/ModelingStrategyDialog";
import { RemediationList } from "../components/RemediationList";
import { SampleRowProofTab } from "../components/SampleRowProofTab";
import { TermHint } from "../components/TermHint";
import { VaultConstraintsTab } from "../components/VaultConstraintsTab";
import { VaultDecisionsTab } from "../components/VaultDecisionsTab";
import { VaultModelHeader } from "../components/VaultModelHeader";
import { VaultModelHoldBridge } from "../components/VaultModelHoldBanner";
import { VaultReadinessHeader } from "../components/VaultReadinessHeader";
import { VaultRunPreviewView } from "../components/VaultRunPreviewView";
import { VaultScorecardTab } from "../components/VaultScorecardTab";
import { VaultScoreTab } from "../components/VaultScoreTab";
import { VaultZoneExplorerTab } from "../components/VaultZoneExplorerTab";
import { parseAppRoute, useProjectStore } from "../store/projectStore";

type VaultTab =
	| "model"
	| "score"
	| "constraints"
	| "scorecard"
	| "proof"
	| "decisions";

export function VaultModelPage() {
	const proj = useProjectStore((s) => s.activeProject);
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const activeStep6Run = useProjectStore((s) => s.activeStep6Run);
	const modelingProgress = useProjectStore((s) => s.modelingProgress);
	const activeRunPolicy = useProjectStore((s) => s.activeRunPolicy);
	const guidedView = useProjectStore((s) => s.guidedView);
	const vaultIr = useProjectStore((s) => s.vaultIr);
	const vaultStatus = useProjectStore((s) => s.vaultStatus);
	const latestFreshness = useProjectStore((s) => s.latestFreshness);
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const navigate = useProjectStore((s) => s.navigate);
	const startRunSse = useProjectStore((s) => s.startRunSse);
	const runControlAction = useProjectStore((s) => s.runControlAction);
	const setActiveStep6Run = useProjectStore((s) => s.setActiveStep6Run);
	const setActiveRunPolicy = useProjectStore((s) => s.setActiveRunPolicy);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const refreshVaultStatus = useProjectStore((s) => s.refreshVaultStatus);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const announce = useProjectStore((s) => s.announce);

	const pid = proj?.project_id ?? "";
	const route = parseAppRoute(
		new URL(currentUrl, "http://localhost").pathname,
		new URL(currentUrl, "http://localhost").search,
	);
	const rawTab = route.query.get("tab") ?? "model";
	const activeTab: VaultTab =
		rawTab === "score" ||
		rawTab === "constraints" ||
		rawTab === "scorecard" ||
		rawTab === "proof" ||
		rawTab === "decisions"
			? rawTab
			: rawTab === "fragility"
				? "constraints"
				: "model";
	const focusDecisionId = route.query.get("decision");
	const focusEntityParam = route.query.get("focus_entity");
	const queryStr = route.query.toString();

	const [selectedEntity, setSelectedEntity] = useState<string | null>(null);
	const [modelLens, setModelLens] = useState<"certified" | "preview">(
		"certified",
	);
	const [activeDecisionCount, setActiveDecisionCount] = useState(0);
	const [strategyOpen, setStrategyOpen] = useState(false);
	const [busy, setBusy] = useState(false);
	const [fullRebuild, setFullRebuild] = useState(false);
	const [scopePreview, setScopePreview] = useState<ExplainScopeResp | null>(
		null,
	);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [hintNotice, setHintNotice] = useState<string | null>(null);
	const pidRef = useRef(pid);
	pidRef.current = pid;
	const prevPidRef = useRef(pid);

	useEffect(() => {
		if (prevPidRef.current !== pid) {
			prevPidRef.current = pid;
			setSelectedEntity(null);
			setFullRebuild(false);
			setScopePreview(null);
			setProblem(null);
			setHintNotice(null);
			setModelLens("certified");
			setActiveDecisionCount(0);
			setBusy(false);
		}
	}, [pid]);

	useEffect(() => {
		if (!pid) return;
		void refreshTick;
		let alive = true;
		void api
			.listModelingDecisions(pid, { status: "ACTIVE" })
			.then((res) => {
				if (alive && Array.isArray(res?.items)) {
					setActiveDecisionCount(res.items.length);
				}
			})
			.catch(() => undefined);
		return () => {
			alive = false;
		};
	}, [pid, refreshTick]);

	useEffect(() => {
		if (!pid || activeStep6Run?.status !== "COMPLETED") return;
		let alive = true;
		void api
			.getProject(pid)
			.then((fresh) => {
				if (alive) setActiveProject(fresh);
			})
			.catch(() => undefined);
		bumpVisibilityRefresh();
		return () => {
			alive = false;
		};
	}, [pid, activeStep6Run?.status, bumpVisibilityRefresh, setActiveProject]);

	useEffect(() => {
		if (!pid || rawTab !== "fragility") return;
		const nextQuery = new URLSearchParams(queryStr);
		nextQuery.set("tab", "constraints");
		navigate(
			`/projects/${encodeURIComponent(pid)}/vault?${nextQuery.toString()}`,
			{
				replace: true,
				bypassDirtyGuard: true,
			},
		);
	}, [pid, rawTab, queryStr, navigate]);

	useEffect(() => {
		if (focusEntityParam) {
			setSelectedEntity(focusEntityParam);
			setModelLens("certified");
		}
	}, [focusEntityParam]);

	const switchTab = (tab: VaultTab) => {
		if (!pid) return;
		navigate(`/projects/${encodeURIComponent(pid)}/vault?tab=${tab}`, {
			bypassDirtyGuard: true,
		});
	};

	const focusEntityInModel = (entityName: string) => {
		if (!pid) return;
		setSelectedEntity(entityName);
		setModelLens("certified");
		navigate(
			`/projects/${encodeURIComponent(pid)}/vault?tab=model&focus_entity=${encodeURIComponent(entityName)}`,
			{ bypassDirtyGuard: true },
		);
	};

	const switchToDecision = (decisionId: string) => {
		if (!pid) return;
		const suffix = decisionId
			? `&decision=${encodeURIComponent(decisionId)}`
			: "";
		navigate(
			`/projects/${encodeURIComponent(pid)}/vault?tab=decisions${suffix}`,
			{ bypassDirtyGuard: true },
		);
	};

	const buildVault = async () => {
		if (!pid || busy) return;
		const reqPid = pid;
		setBusy(true);
		setProblem(null);
		setHintNotice(null);
		try {
			const run = await api.buildVault(reqPid, {
				policy: activeRunPolicy,
				real_row_proving: proj?.settings_snapshot.real_row_proving ?? true,
				seal: false,
				interrupts_mode: "auto",
				full_rebuild: fullRebuild,
				wave_id: proj?.open_wave_id ?? undefined,
			});
			if (pidRef.current !== reqPid) return;
			setActiveStep6Run(run, proj?.active_ontology_rev_id ?? null);
			void startRunSse(reqPid, run.run_id, "step6", {
				backfillLogs: true,
				initialLastSeq: run.last_seq,
			});
			announce("polite", `Started Vault synthesis run ${run.run_id}.`);
		} catch (err) {
			if (pidRef.current === reqPid) setProblem(parseProblemDetails(err));
		} finally {
			if (pidRef.current === reqPid) setBusy(false);
		}
	};

	const freshness = vaultStatus?.freshness ?? latestFreshness;
	const isStale =
		Boolean(proj?.active_vault_ir_rev_id) && (freshness?.is_stale ?? false);
	const showHoldCards =
		activeStep6Run &&
		(activeStep6Run.status === "HOLD_CHECKPOINTED" ||
			activeStep6Run.status === "UNCERTIFIED_DRAFT") &&
		(guidedView?.decision_cards?.length ?? 0) > 0;
	const hasPreviewableStep6Run = Boolean(
		activeStep6Run &&
			(isRunLiveStatus(activeStep6Run.status) ||
				activeStep6Run.status === "HOLD_CHECKPOINTED" ||
				activeStep6Run.status === "UNCERTIFIED_DRAFT"),
	);
	const matchedModeling =
		modelingProgress &&
		activeStep6Run &&
		modelingProgress.runId === activeStep6Run.run_id
			? modelingProgress
			: null;
	const previewAttempt =
		(matchedModeling && matchedModeling.attempt > 0
			? matchedModeling.attempt
			: activeStep6Run?.attempt) || 1;
	const previewMaxAttempts =
		matchedModeling?.maxAttempts ??
		Math.max(
			1,
			CEGAR_POLICY_DEFAULTS[activeStep6Run?.policy ?? activeRunPolicy]?.k_max ??
				1,
		);
	const waveSource =
		proj?.latest_sealed_wave_id ?? proj?.open_wave_id ?? "wave-1";
	const waveMatch = /(\d+)/.exec(waveSource);
	const certifiedWaveNumber =
		vaultIr?.wave_number ?? (waveMatch?.[1] ? Number(waveMatch[1]) : 1);
	const effectiveModelLens =
		modelLens === "preview" && hasPreviewableStep6Run ? "preview" : "certified";

	if (!proj)
		return <p className="text-muted">Select or create a project first.</p>;

	return (
		<div className="stack-md">
			<VaultModelHeader
				project={proj}
				activeRunPolicy={activeRunPolicy}
				fullRebuild={fullRebuild}
				busy={busy}
				isStale={isStale}
				onPolicyChange={setActiveRunPolicy}
				onOpenStrategy={() => setStrategyOpen(true)}
				onFullRebuildChange={setFullRebuild}
				onBusyChange={setBusy}
				onScope={setScopePreview}
				onProblem={setProblem}
				onBuildVault={() => void buildVault()}
				onContinueExport={() =>
					navigate(`/projects/${encodeURIComponent(pid)}/export`)
				}
			/>

			<MilestoneNarratorBar projectId={pid} step="step6" run={activeStep6Run} />

			<ExplainScopePanel
				scope={scopePreview}
				onDismiss={() => setScopePreview(null)}
			/>

			<LiveModelingProgressPanel />

			{isStale && (
				<output className="banner banner-warn row-between">
					<span>
						<span className="term-label">
							<strong>Open wave is stale — Vault rebuild required</strong>
							<TermHint term="stale_wave" />
						</span>{" "}
						({(freshness?.stale_reasons ?? []).join(", ") || "upstream drift"}
						). Decisions or inputs changed since the last build; inline rule
						waivers are disabled until you rebuild the Vault.
					</span>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={busy}
						onClick={() => void buildVault()}
					>
						Rebuild Vault Now
					</button>
				</output>
			)}

			{activeStep6Run?.status === "FAILED" && !problem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>Vault Synthesis Failed ({activeStep6Run.run_id}):</strong>{" "}
						The agent run exited in phase <code>{activeStep6Run.phase}</code>.
						Open Run Log for full diagnostics and remediation steps.
					</div>
				</div>
			)}

			{problem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
					<RemediationList problem={problem} />
				</div>
			)}

			{hintNotice && (
				<output className="banner banner-ok row-between">
					<span>{hintNotice}</span>
					<button
						type="button"
						className="btn btn-ghost btn-sm"
						onClick={() => setHintNotice(null)}
					>
						Dismiss
					</button>
				</output>
			)}

			{showHoldCards && guidedView && activeStep6Run && (
				<VaultModelHoldBridge
					projectId={pid}
					run={activeStep6Run}
					guidedView={guidedView}
					busy={busy}
					isCurrentProject={() => pidRef.current === pid}
					setActiveStep6Run={setActiveStep6Run}
					startRunSse={startRunSse}
					runControlAction={runControlAction}
					bumpVisibilityRefresh={bumpVisibilityRefresh}
					refreshVaultStatus={refreshVaultStatus}
					setHintNotice={setHintNotice}
					setProblem={setProblem}
					announce={announce}
					navigate={navigate}
					onNavigateDecision={switchToDecision}
				/>
			)}

			<VaultReadinessHeader
				key={`hdr-${pid}`}
				projectId={pid}
				hasVaultIr={Boolean(proj.active_vault_ir_rev_id)}
				onOpenScoreTab={() => switchTab("score")}
				onOpenConstraintsTab={() => switchTab("constraints")}
			/>

			<div
				className="tab-strip"
				role="tablist"
				aria-label="Stage 3 Proof Lenses"
			>
				{(
					[
						["model", "Model"],
						["score", "Model Score"],
						["constraints", "Lock-In & Constraints"],
						["scorecard", "Rule Scorecard"],
						["proof", "Sample Proofs"],
						["decisions", `Decisions (${activeDecisionCount})`],
					] as const
				).map(([id, label]) => (
					<button
						key={id}
						type="button"
						role="tab"
						aria-selected={activeTab === id}
						className="tab-btn"
						onClick={() => switchTab(id)}
					>
						{label}
					</button>
				))}
			</div>

			{activeTab === "decisions" ? (
				<VaultDecisionsTab
					projectId={pid}
					focusDecisionId={focusDecisionId}
					onRebuildVault={() => void buildVault()}
				/>
			) : !proj.active_vault_ir_rev_id ? (
				activeTab === "model" && hasPreviewableStep6Run && activeStep6Run ? (
					<VaultRunPreviewView
						projectId={pid}
						runId={activeStep6Run.run_id}
						attempt={previewAttempt}
						maxAttempts={previewMaxAttempts}
					/>
				) : (
					<section className="panel stack-sm">
						<h2 className="h2-serif">No Vault Model Built Yet</h2>
						<p className="text-sm text-muted" style={{ margin: 0 }}>
							Click <strong>Build Vault</strong> above to synthesize and verify
							your Data Vault 2.0 model across Zones Z0–Z4.
						</p>
					</section>
				)
			) : (
				<>
					{activeTab === "model" && (
						<div className="stack-md">
							{hasPreviewableStep6Run && activeStep6Run && (
								<div className="row">
									<fieldset
										className="glossary-view-pill"
										style={{ margin: 0 }}
										aria-label="Model lens switcher"
									>
										<button
											type="button"
											className="zone-chip"
											aria-pressed={effectiveModelLens === "certified"}
											onClick={() => setModelLens("certified")}
										>
											Certified Wave {certifiedWaveNumber}
										</button>
										<button
											type="button"
											className="zone-chip"
											aria-pressed={effectiveModelLens === "preview"}
											onClick={() => setModelLens("preview")}
										>
											Live Draft Preview (Attempt {previewAttempt})
										</button>
									</fieldset>
								</div>
							)}
							{effectiveModelLens === "preview" && activeStep6Run ? (
								<VaultRunPreviewView
									projectId={pid}
									runId={activeStep6Run.run_id}
									attempt={previewAttempt}
									maxAttempts={previewMaxAttempts}
								/>
							) : (
								<VaultZoneExplorerTab
									key={pid}
									projectId={pid}
									selectedEntity={selectedEntity}
									onSelectEntity={setSelectedEntity}
									onRunSampleProofFor={(ent) => {
										setSelectedEntity(ent);
										switchTab("proof");
									}}
								/>
							)}
						</div>
					)}
					{activeTab === "score" && (
						<VaultScoreTab
							key={`score-${pid}`}
							projectId={pid}
							onFocusEntity={focusEntityInModel}
						/>
					)}
					{activeTab === "constraints" && (
						<VaultConstraintsTab
							key={`constraints-${pid}`}
							projectId={pid}
							onFocusEntity={focusEntityInModel}
						/>
					)}
					{activeTab === "scorecard" && (
						<VaultScorecardTab
							projectId={pid}
							onNavigateDecision={switchToDecision}
						/>
					)}
					{activeTab === "proof" && (
						<SampleRowProofTab
							projectId={pid}
							defaultFocusEntity={selectedEntity}
						/>
					)}
				</>
			)}

			<ModelingStrategyDialog
				open={strategyOpen}
				projectId={pid}
				policy={activeRunPolicy}
				preferences={proj.settings_snapshot?.modeling_preferences}
				realRowProving={proj.settings_snapshot?.real_row_proving ?? true}
				provingSampleRows={proj.settings_snapshot?.proving_sample_rows ?? 200}
				onClose={() => setStrategyOpen(false)}
				onSaved={(updated) => {
					setActiveProject(updated);
					bumpVisibilityRefresh();
					void refreshVaultStatus(pid);
				}}
			/>
		</div>
	);
}

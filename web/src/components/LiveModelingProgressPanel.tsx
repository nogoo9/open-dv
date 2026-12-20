import { useId, useMemo, useState } from "react";
import {
	CEGAR_POLICY_DEFAULTS,
	type ModelingProgressPayload,
} from "../api/openapi";
import {
	isModelingProgressPayload,
	MODELING_RECENT_ITEMS_CAP,
} from "../store/modelingProgressSelectors";
import { useProjectStore } from "../store/projectStore";

const MODELING_STEPS = [
	{ phase: "survey", label: "Survey" },
	{ phase: "synthesis", label: "Synthesis" },
	{ phase: "l1_codemods", label: "Lowering" },
	{ phase: "gates", label: "V1–V6 Gates" },
	{ phase: "v7_critic", label: "V7 Critic" },
	{ phase: "v8_horizon", label: "V8 Horizon" },
	{ phase: "certify", label: "Certify" },
] as const;

const PHASE_INDEX_MAP: Record<string, number> = {
	survey: 0,
	"S6-01": 0,
	synthesis: 1,
	"S6-02": 1,
	l1_codemods: 2,
	"S6-03": 2,
	gates: 3,
	"S6-04": 3,
	v7_critic: 4,
	"S6-05": 1,
	v8_horizon: 5,
	"S6-06": 5,
	certify: 6,
	"S6-07": 6,
};

const ITEM_KIND_LABEL: Record<string, string> = {
	shard: "Shard",
	codemod: "Lowering",
	gate: "Check",
	critic: "Review",
	attempt: "Attempt",
	advisory: "Advisory",
};

function formatTokenSummary(tokens: number): string {
	if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}k`;
	return String(tokens);
}

function resolveActiveStepIndex(
	activePhase: string | null,
	runPhase: string | null | undefined,
	runStatus: string | undefined,
): number {
	if (runStatus === "COMPLETED") return MODELING_STEPS.length - 1;
	const candidate = activePhase ?? runPhase ?? "";
	if (candidate in PHASE_INDEX_MAP) {
		return PHASE_INDEX_MAP[candidate] ?? -1;
	}
	return runStatus === "RUNNING" ? 0 : -1;
}

function resolveHandoffCue(
	status: string | undefined,
): { tone: "warn" | "ok" | "danger"; message: string } | null {
	if (status === "HOLD_CHECKPOINTED") {
		return {
			tone: "warn",
			message:
				"Paused for Review: resolve pending steward choices above to resume Vault synthesis.",
		};
	}
	if (status === "UNCERTIFIED_DRAFT") {
		return {
			tone: "warn",
			message:
				"Paused on Uncertified Draft: inspect remaining findings or resume synthesis.",
		};
	}
	if (status === "COMPLETED") {
		return {
			tone: "ok",
			message:
				"Vault synthesis complete: inspect Zones Z0–Z4, Rule Scorecard, and Sample-Row Proof below.",
		};
	}
	if (status === "FAILED") {
		return {
			tone: "danger",
			message:
				"Vault synthesis halted before certification. Inspect the error notice or Run Log for details.",
		};
	}
	return null;
}

export function LiveModelingProgressPanel() {
	const activeStep6Run = useProjectStore((s) => s.activeStep6Run);
	const activeRunPolicy = useProjectStore((s) => s.activeRunPolicy);
	const modelingProgress = useProjectStore((s) => s.modelingProgress);
	const sseEvents = useProjectStore((s) => s.sseEvents);

	const bodyId = useId();
	const runId = activeStep6Run?.run_id ?? modelingProgress?.runId ?? null;
	const runStatus = activeStep6Run?.status;
	const isRunning = runStatus === "RUNNING";

	const [manualToggle, setManualToggle] = useState<{
		runId: string | null;
		status: string | undefined;
		expanded: boolean;
	} | null>(null);

	const expanded =
		manualToggle &&
		manualToggle.runId === runId &&
		manualToggle.status === runStatus
			? manualToggle.expanded
			: isRunning;

	const latestTelemetry = useMemo<ModelingProgressPayload | null>(() => {
		for (let i = sseEvents.length - 1; i >= 0; i -= 1) {
			const ev = sseEvents[i];
			if (
				ev &&
				ev.event_type === "STAGE_UPDATE" &&
				(!runId || ev.run_id === runId) &&
				isModelingProgressPayload(ev.payload)
			) {
				return ev.payload;
			}
		}
		return null;
	}, [sseEvents, runId]);

	const matchedProgress =
		modelingProgress && (!runId || modelingProgress.runId === runId)
			? modelingProgress
			: null;

	const activePhase =
		matchedProgress?.activePhase ?? latestTelemetry?.phase ?? null;
	const activeStepIdx = resolveActiveStepIndex(
		activePhase,
		activeStep6Run?.phase,
		runStatus,
	);

	const policyDefaultMax =
		CEGAR_POLICY_DEFAULTS[activeStep6Run?.policy ?? activeRunPolicy]?.k_max ??
		4;
	const attempt =
		latestTelemetry?.attempt ??
		matchedProgress?.attempt ??
		activeStep6Run?.attempt ??
		0;
	const maxAttempts =
		latestTelemetry?.max_attempts ??
		matchedProgress?.maxAttempts ??
		Math.max(1, policyDefaultMax);

	const completed =
		latestTelemetry?.completed ?? matchedProgress?.completed ?? 0;
	const total = latestTelemetry?.total ?? matchedProgress?.total ?? 0;
	const itemKind =
		latestTelemetry?.item_kind ?? matchedProgress?.itemKind ?? null;
	const itemLabel =
		latestTelemetry?.item_label ?? matchedProgress?.itemLabel ?? "";
	const itemKindLabel = itemKind
		? (ITEM_KIND_LABEL[itemKind] ?? itemKind)
		: null;

	const energyHistory = matchedProgress?.energyHistory ?? [];
	const currentEnergy =
		latestTelemetry?.energy_e ?? matchedProgress?.energyE ?? null;
	const energyTrendLabel =
		energyHistory.length > 0
			? `E: ${energyHistory.join(" → ")}`
			: currentEnergy !== null
				? `E: ${currentEnergy}`
				: null;

	const v1V6Fail =
		latestTelemetry?.v1_v6_fail_count ?? matchedProgress?.v1V6FailCount ?? null;
	const v6bFail =
		latestTelemetry?.v6b_fail_count ?? matchedProgress?.v6bFailCount ?? null;
	const v7Score = latestTelemetry?.v7_score ?? matchedProgress?.v7Score ?? null;

	const hubCount = matchedProgress?.hubCount ?? latestTelemetry?.hub_count ?? 0;
	const linkCount =
		matchedProgress?.linkCount ?? latestTelemetry?.link_count ?? 0;
	const satCount = matchedProgress?.satCount ?? latestTelemetry?.sat_count ?? 0;
	const hasDraftCounts =
		hubCount + linkCount + satCount > 0 ||
		latestTelemetry !== null ||
		matchedProgress?.hubCount !== undefined;

	const turnsUsed =
		latestTelemetry?.turns_used ??
		matchedProgress?.turnsUsed ??
		activeStep6Run?.budget_turns_used ??
		0;
	const tokensUsed =
		latestTelemetry?.tokens_used ??
		matchedProgress?.tokensUsed ??
		activeStep6Run?.budget_tokens_used ??
		0;

	const decisionOverflowDropped =
		matchedProgress?.decisionOverflowDropped ??
		latestTelemetry?.decision_overflow_dropped ??
		0;
	const droppedDecisionIds =
		matchedProgress?.droppedDecisionIds ??
		latestTelemetry?.dropped_decision_ids ??
		[];
	const deltaPlan =
		matchedProgress?.deltaSynthesisPlan ??
		latestTelemetry?.delta_synthesis_plan ??
		null;

	const recentItems = (matchedProgress?.recentItems ?? []).slice(
		-MODELING_RECENT_ITEMS_CAP,
	);
	const overflowCount = matchedProgress?.overflowCount ?? 0;

	const stageSummary =
		latestTelemetry?.stage ??
		matchedProgress?.lastStageLabel ??
		(isRunning
			? "Running Data Vault synthesis..."
			: runStatus === "HOLD_CHECKPOINTED"
				? "Paused for Review"
				: runStatus === "UNCERTIFIED_DRAFT"
					? "Paused on Uncertified Draft"
					: runStatus === "COMPLETED"
						? "Vault synthesis complete"
						: "Ready to build Data Vault 2.0 model");

	const handoffCue = resolveHandoffCue(runStatus);

	return (
		<section
			className="card-subtle discovery-progress-panel stack-sm"
			aria-label="Live Modeling Progress"
		>
			<div className="row-between" style={{ gap: 10 }}>
				<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
					<button
						type="button"
						className="btn btn-sm discovery-toggle-btn"
						aria-expanded={expanded}
						aria-controls={bodyId}
						onClick={() =>
							setManualToggle({
								runId,
								status: runStatus,
								expanded: !expanded,
							})
						}
					>
						<span>{expanded ? "▾" : "▸"}</span>
						<span>Modeling Progress</span>
					</button>
					{(attempt > 0 || activeStep6Run) && (
						<span className="pill mono">
							Attempt {attempt}/{maxAttempts}
						</span>
					)}
					{energyTrendLabel && (
						<span
							className={`pill mono ${currentEnergy === 0 ? "pill-ok" : "pill-warn"}`}
						>
							{energyTrendLabel}
						</span>
					)}
					{itemLabel && (
						<span className="pill mono">
							{itemKindLabel ? `${itemKindLabel}: ` : ""}
							{itemLabel}
							{total > 0 ? ` (${completed}/${total})` : ""}
						</span>
					)}
					<span className="text-sm text-muted">{stageSummary}</span>
				</div>

				<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
					<span className="pill mono">
						{turnsUsed} {turnsUsed === 1 ? "turn" : "turns"} ·{" "}
						{formatTokenSummary(tokensUsed)} tokens
					</span>
				</div>
			</div>

			{expanded && (
				<div id={bodyId} className="stack-sm discovery-progress-body">
					<ol
						className="discovery-stepper"
						aria-label="Vault modeling workflow steps"
					>
						{MODELING_STEPS.map((step, idx) => {
							const state =
								runStatus === "COMPLETED" ||
								(activeStepIdx >= 0 && idx < activeStepIdx)
									? "done"
									: idx === activeStepIdx
										? "active"
										: "pending";
							return (
								<li
									key={step.phase}
									className="discovery-step"
									data-state={state}
									aria-current={state === "active" ? "step" : undefined}
								>
									<span className="discovery-step-num" aria-hidden="true">
										{state === "done" ? "✓" : idx + 1}
									</span>
									<span>{step.label}</span>
								</li>
							);
						})}
					</ol>

					<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{itemLabel ? (
								<span className="text-sm">
									<strong>Active target:</strong>{" "}
									<span className="mono">{itemLabel}</span>
									{total > 0 ? ` (${completed}/${total})` : ""}
								</span>
							) : (
								<span className="text-sm text-muted">{stageSummary}</span>
							)}
						</div>

						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{v1V6Fail !== null && (
								<span
									className={`pill ${v1V6Fail === 0 ? "pill-ok" : "pill-err"}`}
								>
									{v1V6Fail} structural {v1V6Fail === 1 ? "issue" : "issues"}
								</span>
							)}
							{v6bFail !== null && (
								<span
									className={`pill ${v6bFail === 0 ? "pill-ok" : "pill-warn"}`}
								>
									{v6bFail} advisory {v6bFail === 1 ? "note" : "notes"}
								</span>
							)}
							{v7Score !== null && (
								<span className="pill mono">V7 Score: {v7Score}/100</span>
							)}
							{hasDraftCounts && (
								<>
									<span className="pill mono">
										{hubCount} {hubCount === 1 ? "Hub" : "Hubs"}
									</span>
									<span className="pill mono">
										{linkCount} {linkCount === 1 ? "Link" : "Links"}
									</span>
									<span className="pill pill-sal mono">
										{satCount} {satCount === 1 ? "Satellite" : "Satellites"}
									</span>
								</>
							)}
						</div>
					</div>

					{total > 0 && (
						<div className="stack-xs">
							<div className="row-between text-xs text-muted">
								<span>
									{itemKind === "shard"
										? `Shard ${Math.min(completed, total)}/${total}`
										: `${itemKindLabel ?? "Step"} ${Math.min(completed, total)}/${total}`}
								</span>
								<span className="mono">
									{Math.round((Math.min(completed, total) / total) * 100)}%
								</span>
							</div>
							<progress
								className="discovery-progress-bar"
								value={Math.min(completed, total)}
								max={total}
								aria-label="Modeling step completion"
							/>
						</div>
					)}

					{(decisionOverflowDropped > 0 || droppedDecisionIds.length > 0) && (
						<output className="banner banner-warn">
							<strong>Decision context cap reached:</strong>{" "}
							{Math.max(decisionOverflowDropped, droppedDecisionIds.length)}{" "}
							older steward{" "}
							{Math.max(decisionOverflowDropped, droppedDecisionIds.length) ===
							1
								? "decision was"
								: "decisions were"}{" "}
							omitted from the agent prompt due to the 1,500-token decision
							budget
							{droppedDecisionIds.length > 0
								? ` (${droppedDecisionIds.slice(0, 5).join(", ")}${droppedDecisionIds.length > 5 ? ", …" : ""})`
								: ""}
							.
						</output>
					)}

					{deltaPlan && (
						<section
							className="row"
							style={{ flexWrap: "wrap", gap: 6 }}
							aria-label="Delta Synthesis Plan Summary"
						>
							<span className="pill pill-sal mono">
								Delta Reused:{" "}
								{(deltaPlan.carried_forward_entity_names ?? []).length} entities
							</span>
							<span className="pill pill-warn mono">
								Re-synthesized: {(deltaPlan.dirty_table_ids ?? []).length}{" "}
								tables / {(deltaPlan.dirty_entity_names ?? []).length} entities
							</span>
							{(deltaPlan.invalidated_z3_names ?? []).length > 0 && (
								<span className="pill mono">
									Invalidated Z3:{" "}
									{(deltaPlan.invalidated_z3_names ?? []).length}
								</span>
							)}
							{deltaPlan.full_rebuild && (
								<span className="pill pill-err">Full Rebuild</span>
							)}
						</section>
					)}

					{(recentItems.length > 0 || overflowCount > 0) && (
						<div className="stack-xs">
							<div className="row-between">
								<span className="field-label">
									Recent Modeling Activity ({recentItems.length}
									{overflowCount > 0
										? ` · +${overflowCount} earlier items`
										: ""}
									)
								</span>
							</div>
							<ul
								className="discovery-progress-feed"
								aria-label="Recent modeling activity"
							>
								{overflowCount > 0 && (
									<li className="text-xs text-muted">
										+{overflowCount} earlier items
									</li>
								)}
								{(() => {
									const seenFeed = new Map<string, number>();
									return recentItems.map((item) => {
										const occ = (seenFeed.get(item) ?? 0) + 1;
										seenFeed.set(item, occ);
										return (
											<li
												key={occ === 1 ? item : `${item}#${occ}`}
												className="mono text-xs"
											>
												{item}
											</li>
										);
									});
								})()}
							</ul>
						</div>
					)}

					{handoffCue && (
						<div
							className={
								handoffCue.tone === "ok"
									? "banner banner-ok discovery-handoff"
									: handoffCue.tone === "danger"
										? "banner banner-danger discovery-handoff"
										: "banner banner-warn discovery-handoff"
							}
						>
							{handoffCue.message}
						</div>
					)}
				</div>
			)}
		</section>
	);
}

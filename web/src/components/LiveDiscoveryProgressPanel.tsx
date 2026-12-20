import { useId, useMemo, useState } from "react";
import { useProjectStore } from "../store/projectStore";
import {
	DISCOVERY_RECENT_ITEMS_CAP,
	isDiscoveryProgressPayload,
} from "../store/visibilitySelectors";
import { DocumentScanSummaryCard } from "./DocumentScanSummaryCard";

const COLD_START_STEPS = [
	"Draft Glossary",
	"Review & Pin Glossary",
	"Discover Concepts",
	"Review & Commit",
] as const;

const PINNED_OR_FIBO_STEPS = ["Discover Concepts", "Review & Commit"] as const;

const ITEM_KIND_LABEL: Record<string, string> = {
	shard: "Group",
	table: "Table",
	document: "Document",
	batch: "Batch",
	concept: "Concept",
};

function formatTokenSummary(tokens: number): string {
	if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}k`;
	return String(tokens);
}

function resolveActiveStepIndex(
	isColdStart: boolean,
	activePhase: string | null,
	runPhase: string | null | undefined,
	runStatus: string | undefined,
): number {
	const phase = activePhase ?? "";
	if (isColdStart) {
		if (
			runStatus === "COMPLETED" ||
			phase === "review_commit" ||
			(runStatus === "HOLD_CHECKPOINTED" && runPhase !== "glossary_approval")
		) {
			return 3;
		}
		if (
			phase === "phase_b_grounding" ||
			phase === "phase_b_reranking" ||
			phase === "phase_b_discovery" ||
			phase === "phase_b_doc_enrichment"
		) {
			return 2;
		}
		if (phase === "steward_glossary_gate" || runPhase === "glossary_approval") {
			return 1;
		}
		if (phase === "phase_a_glossary" || phase === "document_scan") return 0;
		return runStatus === "RUNNING" ? 0 : -1;
	}
	if (
		runStatus === "COMPLETED" ||
		runStatus === "HOLD_CHECKPOINTED" ||
		phase === "review_commit"
	) {
		return 1;
	}
	if (
		phase === "document_scan" ||
		phase === "phase_b_grounding" ||
		phase === "phase_b_reranking" ||
		phase === "phase_b_discovery" ||
		phase === "phase_b_doc_enrichment" ||
		runStatus === "RUNNING"
	) {
		return 0;
	}
	return -1;
}

function resolveHandoffCue(
	status: string | undefined,
	runPhase: string | null | undefined,
): { tone: "warn" | "ok" | "danger"; message: string } | null {
	if (status === "HOLD_CHECKPOINTED") {
		if (runPhase === "glossary_approval") {
			return {
				tone: "warn",
				message:
					"Paused for Review: inspect and approve the staged glossary in Draft Glossary & Holds to continue discovery.",
			};
		}
		return {
			tone: "warn",
			message:
				"Paused for Review: answer pending clarification questions in Draft Glossary & Holds to resume discovery.",
		};
	}
	if (status === "COMPLETED") {
		return {
			tone: "ok",
			message:
				"Discovery complete: review staged concepts in Ontology Explorer or Extracted Evidence, then click Validate & Save.",
		};
	}
	if (status === "FAILED") {
		return {
			tone: "danger",
			message:
				"Discovery halted before completion. Inspect the error notice or Run Log for details.",
		};
	}
	return null;
}

export function LiveDiscoveryProgressPanel() {
	const activeProject = useProjectStore((s) => s.activeProject);
	const activeStep4Run = useProjectStore((s) => s.activeStep4Run);
	const glossaryState = useProjectStore((s) => s.glossaryState);
	const discoveryProgress = useProjectStore((s) => s.discoveryProgress);
	const guidedView = useProjectStore((s) => s.guidedView);
	const sseEvents = useProjectStore((s) => s.sseEvents);

	const bodyId = useId();
	const runId = activeStep4Run?.run_id ?? discoveryProgress?.runId ?? null;
	const runStatus = activeStep4Run?.status;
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

	const latestTelemetry = useMemo(() => {
		for (let i = sseEvents.length - 1; i >= 0; i -= 1) {
			const ev = sseEvents[i];
			if (
				ev &&
				ev.event_type === "STAGE_UPDATE" &&
				(!runId || ev.run_id === runId) &&
				isDiscoveryProgressPayload(ev.payload)
			) {
				return ev.payload;
			}
		}
		return null;
	}, [sseEvents, runId]);

	const domainMode =
		activeProject?.settings_snapshot.domain_mode ?? "arbitrary";
	const hasPinnedGlossary = Boolean(
		glossaryState?.status === "ACTIVE" && glossaryState?.active_sha256,
	);
	const activePhase = discoveryProgress?.activePhase ?? null;
	const isPhaseAActive =
		activePhase === "phase_a_glossary" ||
		activePhase === "steward_glossary_gate" ||
		activeStep4Run?.phase === "glossary_approval";
	const isColdStart =
		domainMode !== "fibo" && (!hasPinnedGlossary || isPhaseAActive);

	const steps = isColdStart ? COLD_START_STEPS : PINNED_OR_FIBO_STEPS;
	const activeStepIdx = resolveActiveStepIndex(
		isColdStart,
		activePhase,
		activeStep4Run?.phase,
		runStatus,
	);

	const turnsUsed =
		latestTelemetry?.turns_used ?? activeStep4Run?.budget_turns_used ?? 0;
	const tokensUsed =
		latestTelemetry?.tokens_used ?? activeStep4Run?.budget_tokens_used ?? 0;

	const recentItems = (discoveryProgress?.recentItems ?? []).slice(
		-DISCOVERY_RECENT_ITEMS_CAP,
	);
	const overflowCount = discoveryProgress?.overflowCount ?? 0;
	const completed = discoveryProgress?.completed ?? 0;
	const total = discoveryProgress?.total ?? 0;
	const itemLabel = discoveryProgress?.itemLabel ?? "";
	const itemKindLabel = discoveryProgress?.itemKind
		? (ITEM_KIND_LABEL[discoveryProgress.itemKind] ??
			discoveryProgress.itemKind)
		: null;
	const stageSummary =
		latestTelemetry?.stage ??
		(isRunning
			? "Running concept discovery..."
			: runStatus === "HOLD_CHECKPOINTED"
				? "Paused for Review"
				: runStatus === "COMPLETED"
					? "Discovery complete"
					: "Ready to discover business concepts");

	const retrievalMetrics =
		latestTelemetry?.enrichment_retrieval_metrics ??
		discoveryProgress?.enrichmentRetrievalMetrics ??
		null;
	const retrievalScalars = retrievalMetrics
		? Object.entries(retrievalMetrics).filter(
				(entry): entry is [string, number] => typeof entry[1] === "number",
			)
		: [];
	const handoffCue = resolveHandoffCue(runStatus, activeStep4Run?.phase);
	const modeLabel =
		domainMode === "fibo"
			? `FIBO (${activeProject?.domain_namespace ?? "fibo"})`
			: domainMode === "glossary"
				? `Enterprise Glossary (${activeProject?.domain_namespace ?? "default"})`
				: `Arbitrary Cold Start (${activeProject?.domain_namespace ?? "default"})`;

	return (
		<section
			className="card-subtle discovery-progress-panel stack-sm"
			aria-label="Live Discovery Progress"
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
						<span>Discovery Progress</span>
					</button>
					<span className="pill">{modeLabel}</span>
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
						aria-label="Discovery workflow steps"
					>
						{steps.map((label, idx) => {
							const state =
								runStatus === "COMPLETED" ||
								(activeStepIdx >= 0 && idx < activeStepIdx)
									? "done"
									: idx === activeStepIdx
										? "active"
										: "pending";
							return (
								<li
									key={label}
									className="discovery-step"
									data-state={state}
									aria-current={state === "active" ? "step" : undefined}
								>
									<span className="discovery-step-num" aria-hidden="true">
										{state === "done" ? "✓" : idx + 1}
									</span>
									<span>{label}</span>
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
							{discoveryProgress &&
								discoveryProgress.extractedTermsCount > 0 && (
									<span className="pill">
										{discoveryProgress.extractedTermsCount} extracted{" "}
										{discoveryProgress.extractedTermsCount === 1
											? "term"
											: "terms"}
									</span>
								)}
							{discoveryProgress &&
								discoveryProgress.stagedConceptsCount > 0 && (
									<span className="pill pill-sal">
										{discoveryProgress.stagedConceptsCount} staged{" "}
										{discoveryProgress.stagedConceptsCount === 1
											? "concept"
											: "concepts"}
									</span>
								)}
						</div>
					</div>

					{total > 0 && (
						<progress
							className="discovery-progress-bar"
							value={Math.min(completed, total)}
							max={total}
							aria-label="Discovery batch completion"
						/>
					)}

					{retrievalScalars.length > 0 && (
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{retrievalScalars.map(([k, v]) => (
								<span key={k} className="pill mono text-xs">
									{k.replaceAll("_", " ")}: {v}
								</span>
							))}
						</div>
					)}

					{activeStep4Run && guidedView?.document_scan_summary && (
						<DocumentScanSummaryCard
							summary={guidedView.document_scan_summary}
						/>
					)}

					{(recentItems.length > 0 || overflowCount > 0) && (
						<div className="stack-xs">
							<div className="row-between">
								<span className="field-label">
									Recent Discoveries ({recentItems.length}
									{overflowCount > 0
										? ` · +${overflowCount} earlier items`
										: ""}
									)
								</span>
							</div>
							<ul
								className="discovery-progress-feed"
								aria-label="Recent discovery items"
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

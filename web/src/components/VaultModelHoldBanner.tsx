import { api, parseProblemDetails } from "../api/client";
import {
	type GuidedRunView,
	type HorizonActionReq,
	isRunLiveStatus,
	type ProblemDetails,
	type RunControlReq,
	type RunStateResp,
	type WaiverSubmitReq,
} from "../api/openapi";
import { VaultHoldCardsSection } from "./VaultHoldCardsSection";

export interface VaultModelHoldBridgeProps {
	projectId: string;
	run: RunStateResp;
	guidedView: GuidedRunView;
	busy: boolean;
	isCurrentProject: () => boolean;
	setActiveStep6Run: (run: RunStateResp) => void;
	startRunSse: (
		pid: string,
		runId: string,
		step: "step6",
		opts: { backfillLogs: boolean; initialLastSeq: number },
	) => Promise<void>;
	runControlAction: (
		step: "step6",
		runId: string,
		req: RunControlReq,
	) => Promise<RunStateResp>;
	bumpVisibilityRefresh: () => void;
	refreshVaultStatus: (pid: string) => Promise<void>;
	setHintNotice: (msg: string | null) => void;
	setProblem: (problem: ProblemDetails | null) => void;
	announce: (level: "polite" | "assertive", msg: string) => void;
	navigate: (to: string) => void;
	onNavigateDecision: (decisionId: string) => void;
}

/** Wires Step 6 hold/horizon/waiver/hint callbacks with stale-project guards (D16 split). */
export function VaultModelHoldBridge({
	projectId,
	run,
	guidedView,
	busy,
	isCurrentProject,
	setActiveStep6Run,
	startRunSse,
	runControlAction,
	bumpVisibilityRefresh,
	refreshVaultStatus,
	setHintNotice,
	setProblem,
	announce,
	navigate,
	onNavigateDecision,
}: VaultModelHoldBridgeProps) {
	return (
		<VaultHoldCardsSection
			projectId={projectId}
			run={run}
			guidedView={guidedView}
			busy={busy}
			onSubmitDecision={async (answers) => {
				setHintNotice(null);
				const next = await api.submitVaultDecisions(projectId, run.run_id, {
					answers,
				});
				if (!isCurrentProject()) return;
				setActiveStep6Run(next);
				bumpVisibilityRefresh();
				if (isRunLiveStatus(next.status)) {
					void startRunSse(projectId, next.run_id, "step6", {
						backfillLogs: true,
						initialLastSeq: 0,
					});
				}
			}}
			onSubmitHorizon={async (req: HorizonActionReq) => {
				setHintNotice(null);
				const next = await api.submitHorizonSteering(
					projectId,
					run.run_id,
					req,
				);
				if (!isCurrentProject()) return;
				setActiveStep6Run(next);
				if (isRunLiveStatus(next.status)) {
					void startRunSse(projectId, next.run_id, "step6", {
						backfillLogs: true,
						initialLastSeq: 0,
					});
				}
			}}
			onSubmitWaiver={async (req: WaiverSubmitReq) => {
				await api.submitVaultWaiver(projectId, req);
				if (!isCurrentProject()) return;
				bumpVisibilityRefresh();
				void refreshVaultStatus(projectId);
			}}
			onAskAiRefactor={async (card) => {
				setProblem(null);
				try {
					const next = await runControlAction("step6", run.run_id, {
						action: "hint",
						hint: `Resolve ${card.title} without waivers.`,
					});
					if (!isCurrentProject()) return;
					const isPaused =
						next.status === "HOLD_CHECKPOINTED" ||
						next.status === "UNCERTIFIED_DRAFT";
					const msg = isPaused
						? `Hint queued for ${card.title}. It will apply on the next resume or rebuild without auto-resuming.`
						: `Hint queued for ${card.title}.`;
					setHintNotice(msg);
					announce("polite", msg);
				} catch (err) {
					if (isCurrentProject()) setProblem(parseProblemDetails(err));
				}
			}}
			onNavigateStep4={() =>
				navigate(
					`/projects/${encodeURIComponent(projectId)}/concepts?tab=holds`,
				)
			}
			onNavigateDecision={onNavigateDecision}
		/>
	);
}

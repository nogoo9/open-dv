import { useEffect, useMemo, useState } from "react";
import type {
	GuidedDecisionCard as GuidedDecisionCardDTO,
	GuidedRunView,
	HorizonActionReq,
	RunStateResp,
	WaiverSubmitReq,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { GuidedDecisionCard } from "./GuidedDecisionCard";

export interface VaultHoldCardsSectionProps {
	projectId: string;
	run: RunStateResp;
	guidedView: GuidedRunView;
	busy?: boolean;
	onSubmitDecision: (answers: Record<string, string>) => Promise<void>;
	onSubmitHorizon: (req: HorizonActionReq) => Promise<void>;
	onSubmitWaiver: (req: WaiverSubmitReq) => Promise<void>;
	onAskAiRefactor: (card: GuidedDecisionCardDTO) => Promise<void>;
	onNavigateStep4: (step4RunId: string | null) => void;
	onNavigateDecision: (decisionId: string) => void;
}

function seedHoldAnswers(
	cards: readonly GuidedDecisionCardDTO[],
): Record<string, string> {
	const seeded: Record<string, string> = {};
	for (const card of cards) {
		const def = card.recommended_option_id || card.options[0]?.option_id || "";
		if (def) seeded[card.card_id] = def;
	}
	return seeded;
}

export function VaultHoldCardsSection({
	projectId,
	run,
	guidedView,
	busy = false,
	onSubmitDecision,
	onSubmitHorizon,
	onSubmitWaiver,
	onAskAiRefactor,
	onNavigateStep4,
	onNavigateDecision,
}: VaultHoldCardsSectionProps) {
	const setDirtyFlag = useProjectStore((s) => s.setDirtyFlag);
	const holdCards = useMemo(
		() =>
			guidedView.decision_cards.filter(
				(c) => c.source_step === "step6_hold" && !c.is_non_waivable_conflict,
			),
		[guidedView.decision_cards],
	);
	const holdKey = holdCards.map((c) => c.card_id).join("|");
	const isBatchHold = holdCards.length > 1;
	const isDraining = run.status === "HOLD_REQUESTED";

	const [pendingHoldAnswers, setPendingHoldAnswers] = useState<
		Record<string, string>
	>(() => seedHoldAnswers(holdCards));

	useEffect(() => {
		void run.run_id;
		void holdKey;
		setPendingHoldAnswers(seedHoldAnswers(holdCards));
	}, [run.run_id, holdKey, holdCards]);

	const allHoldAnswered =
		holdCards.length > 0 &&
		holdCards.every((c) =>
			Boolean((pendingHoldAnswers[c.card_id] ?? "").trim()),
		);

	const submitAllHolds = async () => {
		if (!isBatchHold || busy || isDraining || !allHoldAnswered) return;
		const answers: Record<string, string> = {};
		for (const c of holdCards) {
			const val = (pendingHoldAnswers[c.card_id] ?? "").trim();
			if (val) answers[c.card_id] = val;
		}
		await onSubmitDecision(answers);
		setDirtyFlag("step6Decisions", false);
	};

	return (
		<div className="stack-md">
			{guidedView.decision_cards.map((card) => {
				const isScopedHold =
					card.source_step === "step6_hold" && !card.is_non_waivable_conflict;
				return (
					<GuidedDecisionCard
						key={card.card_id}
						card={card}
						run={run}
						projectId={projectId}
						v6bTarget={guidedView.v6b_waiver_targets?.[card.card_id] ?? null}
						waveNumber={guidedView.readiness_brief?.wave_number ?? 1}
						step4RunId={guidedView.step4_run_id}
						busy={busy}
						batchedHoldMode={isBatchHold && isScopedHold}
						onHoldValueChange={(cid, val) =>
							setPendingHoldAnswers((prev) => ({ ...prev, [cid]: val }))
						}
						onNavigateDecision={onNavigateDecision}
						onSubmitDecision={onSubmitDecision}
						onSubmitHorizon={onSubmitHorizon}
						onSubmitWaiver={onSubmitWaiver}
						onAskAiRefactor={onAskAiRefactor}
						onNavigateStep4={onNavigateStep4}
					/>
				);
			})}

			{isBatchHold && (
				<div className="panel row-between">
					<span className="text-sm text-muted">
						{holdCards.length} pending clarification choices will be recorded
						and resumed together.
					</span>
					<button
						type="button"
						className="btn btn-primary"
						disabled={busy || isDraining || !allHoldAnswered}
						onClick={() => void submitAllHolds()}
					>
						Submit All Choices &amp; Resume →
					</button>
				</div>
			)}
		</div>
	);
}

import { useProjectStore } from "../store/projectStore";

export interface HoldActionBannerProps {
	projectId: string;
	onJumpToHolds: () => void;
}

export function HoldActionBanner({
	projectId,
	onJumpToHolds,
}: HoldActionBannerProps) {
	const activeStep4Run = useProjectStore((s) => s.activeStep4Run);
	const glossaryState = useProjectStore((s) => s.glossaryState);
	const stage1QueueActiveDetail = useProjectStore(
		(s) => s.stage1QueueActiveDetail,
	);
	const setStage1QueueActiveDetail = useProjectStore(
		(s) => s.setStage1QueueActiveDetail,
	);
	const navigate = useProjectStore((s) => s.navigate);
	const isDirty = useProjectStore((s) => s.isDirty);

	const showHoldBanner = activeStep4Run?.status === "HOLD_CHECKPOINTED";
	if (!stage1QueueActiveDetail && !showHoldBanner) return null;

	const setupHref = `/projects/${encodeURIComponent(projectId)}/setup`;
	const pendingQuestions = (activeStep4Run?.pending_questions ?? []).filter(
		(q) => "question_id" in q,
	);
	const nonGlossaryQuestions = pendingQuestions.filter(
		(q) => q.question_id !== "glossary_approval",
	);
	const isGlossaryHold =
		activeStep4Run?.phase === "glossary_approval" ||
		pendingQuestions.some((q) => q.question_id === "glossary_approval");
	const badgeCount = isGlossaryHold
		? Math.max(1, pendingQuestions.length)
		: Math.max(1, nonGlossaryQuestions.length);
	const isPatch = glossaryState?.draft_kind === "patch";
	const dirty = isDirty();

	return (
		<div className="stack-sm">
			{stage1QueueActiveDetail && (
				<output
					className="callout-amber row-between"
					aria-label="Stage 1 Processing Active"
					style={{ flexWrap: "wrap", gap: 10 }}
				>
					<div className="stack-xs" style={{ flex: "1 1 320px" }}>
						<div className="row" style={{ gap: 8 }}>
							<span className="pill pill-warn">Stage 1 Active</span>
							<strong>File upload or document scan in progress</strong>
						</div>
						<p className="text-sm" style={{ margin: 0 }}>
							Stage 1 upload or OCR processing is currently running for this
							project. Wait for Stage 1 to finish before starting or resuming
							concept discovery.
						</p>
						{stage1QueueActiveDetail.detail && (
							<p className="text-xs text-muted" style={{ margin: 0 }}>
								{stage1QueueActiveDetail.detail}
							</p>
						)}
					</div>
					<div className="row" style={{ gap: 8 }}>
						<a
							href={setupHref}
							className="btn btn-sm"
							onClick={(e) => {
								e.preventDefault();
								navigate(setupHref);
							}}
						>
							Open Stage 1 Setup →
						</a>
						<button
							type="button"
							className="btn btn-ghost btn-sm"
							onClick={() => setStage1QueueActiveDetail(null)}
						>
							Dismiss
						</button>
					</div>
				</output>
			)}

			{showHoldBanner && (
				<output
					className="callout-coral row-between"
					aria-label="Action Required"
					style={{ flexWrap: "wrap", gap: 10 }}
				>
					<div className="stack-xs" style={{ flex: "1 1 340px" }}>
						<div className="row" style={{ gap: 8 }}>
							<span className="pill pill-warn">Action Required</span>
							<span className="pill">Paused for Review</span>
							<span className="pill pill-dark">{badgeCount} pending</span>
						</div>
						<strong style={{ color: "#141413" }}>
							{isGlossaryHold
								? isPatch
									? "Incremental Glossary Update ready for review"
									: "Draft domain glossary ready for review"
								: `Clarification needed (${badgeCount} ${badgeCount === 1 ? "question" : "questions"})`}
						</strong>
						<p className="text-sm" style={{ margin: 0, color: "#3d3d3a" }}>
							{isGlossaryHold
								? "Discovery is paused for review until you approve, edit, or reject the staged domain glossary. Resolving it resumes concept discovery automatically."
								: "Discovery is paused for review until a Steward answers the pending clarification prompts."}
						</p>
						{dirty && (
							<p
								className="text-sm font-semibold"
								style={{ margin: 0, color: "#8f442d" }}
							>
								Unsaved edits detected: validate and save or discard your local
								Stage 2 changes before resuming.
							</p>
						)}
					</div>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						onClick={onJumpToHolds}
					>
						Review in Draft Glossary &amp; Holds →
					</button>
				</output>
			)}
		</div>
	);
}

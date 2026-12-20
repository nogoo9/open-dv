import { useState } from "react";
import { isRunLiveStatus, type RunStateResp } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { RunControlDialog, type RunControlMode } from "./RunControlDialog";

export interface MilestoneNarratorBarProps {
	projectId: string;
	step: "step4" | "step6";
	run: RunStateResp | null;
	onControlComplete?: (next: RunStateResp) => void;
}

const fmtTok = (n: number) =>
	n >= 1000 ? `${Math.round(n / 1000)}k` : String(n);

export function MilestoneNarratorBar({
	projectId,
	step,
	run,
	onControlComplete,
}: MilestoneNarratorBarProps) {
	const milestoneEvents = useProjectStore((s) => s.milestoneEvents);
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const resolveEffectiveBudget = useProjectStore(
		(s) => s.resolveEffectiveBudget,
	);
	const runControlAction = useProjectStore((s) => s.runControlAction);
	const navigate = useProjectStore((s) => s.navigate);

	const [ctrlMode, setCtrlMode] = useState<RunControlMode | null>(null);
	const [busy, setBusy] = useState(false);

	const budget = resolveEffectiveBudget(
		new URL(currentUrl, "http://localhost").pathname,
		new URL(currentUrl, "http://localhost").search,
	);
	const stepMilestones = milestoneEvents.filter((ev) =>
		run ? ev.run_id === run.run_id : ev.event_type === "STAGE_UPDATE",
	);
	const latest = stepMilestones.at(-1) ?? null;
	const encPid = encodeURIComponent(projectId);
	const live = isRunLiveStatus(run?.status);

	const quickControl = async (action: "pause" | "accept-best") => {
		if (!run || busy) return;
		setBusy(true);
		try {
			const next = await runControlAction(step, run.run_id, { action });
			onControlComplete?.(next);
		} finally {
			setBusy(false);
		}
	};

	return (
		<section
			className="card-dark row-between"
			aria-label="Live Agent Milestone & Budget Bar"
			style={{ flexWrap: "wrap", gap: 10 }}
		>
			<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
				<span className="pill pill-dark">
					{run
						? `${run.step.toUpperCase()} · ${run.status}`
						: `${step.toUpperCase()} · IDLE`}
				</span>
				<span className="pill pill-dark mono">
					{budget.turns}/{budget.max_turns} turns · {fmtTok(budget.tokens)}/
					{fmtTok(budget.max_tokens)} tokens · {budget.elapsed_seconds}/
					{budget.timeout_seconds}s
				</span>
				{latest && (
					<span className="text-sm" style={{ color: "var(--on-dark-soft)" }}>
						{live && latest.event_type === "HOLD_CHECKPOINTED" ? (
							"Resuming run..."
						) : (
							<>
								[{latest.event_type} #{latest.seq}]{" "}
								{String(
									latest.payload.stage ??
										latest.payload.stage_id ??
										latest.payload.summary ??
										latest.payload.message ??
										"",
								)}
							</>
						)}
					</span>
				)}
			</div>

			<div className="row" style={{ gap: 6 }}>
				{run && (
					<>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() =>
								navigate(
									`/projects/${encPid}/runs/${encodeURIComponent(run.run_id)}${latest ? `?seq=${latest.seq}` : ""}`,
								)
							}
						>
							Run Log ({run.run_id} · #{run.last_seq})
						</button>
						{live && (
							<>
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => setCtrlMode("pause")}
								>
									Pause
								</button>
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => setCtrlMode("hint")}
								>
									Send Hint
								</button>
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => setCtrlMode("raise-budget")}
								>
									+ Budget
								</button>
							</>
						)}
						{step === "step6" &&
							(live ||
								run.status === "UNCERTIFIED_DRAFT" ||
								run.status === "HOLD_CHECKPOINTED") && (
								<button
									type="button"
									className="btn btn-danger btn-sm"
									disabled={busy}
									onClick={() => void quickControl("accept-best")}
								>
									Accept Best
								</button>
							)}
					</>
				)}
			</div>

			{run && ctrlMode && (
				<RunControlDialog
					open
					run={run}
					initialMode={ctrlMode}
					onClose={() => setCtrlMode(null)}
				/>
			)}
		</section>
	);
}

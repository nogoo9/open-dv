import type { Stage1JobRecord } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { RemediationList } from "./RemediationList";

export interface Stage1JobQueuePanelProps {
	projectId: string;
	locked?: boolean;
}

const STATUS_PILL_CLASS: Record<Stage1JobRecord["status"], string> = {
	QUEUED: "pill-warn",
	RUNNING: "pill-sal",
	COMPLETED: "pill-ok",
	FAILED: "pill-err",
	CANCELLED: "",
};

function getJobRetryState(
	job: Stage1JobRecord,
	pendingUploadJobIds: string[],
	locked = false,
): { retryDisabled: boolean; needsReselect: boolean } {
	const hasFileHandle = pendingUploadJobIds.includes(job.job_id);
	const retryDisabled =
		locked ||
		!job.retryable ||
		(job.kind === "upload_ingest" && !hasFileHandle);
	const needsReselect =
		job.status === "FAILED" &&
		job.kind === "upload_ingest" &&
		job.retryable &&
		!hasFileHandle;
	return { retryDisabled, needsReselect };
}

export function Stage1ConceptsBanner({ projectId }: { projectId: string }) {
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const pendingUploadJobIds = useProjectStore((s) => s.pendingUploadJobIds);
	const retryStage1JobAction = useProjectStore((s) => s.retryStage1JobAction);
	const deleteStage1JobAction = useProjectStore((s) => s.deleteStage1JobAction);
	const navigate = useProjectStore((s) => s.navigate);

	const hasActiveStage1 =
		(stage1Queue?.queued_count ?? 0) + (stage1Queue?.running_count ?? 0) > 0;
	const failedStage1Jobs = (stage1Queue?.jobs ?? []).filter(
		(j) => j.status === "FAILED",
	);

	if (hasActiveStage1) {
		return (
			<output className="callout-amber row-between">
				<span className="text-sm">
					<strong>Stage 1 Ingestion Active:</strong>{" "}
					{stage1Queue?.running_count ?? 0} running,{" "}
					{stage1Queue?.queued_count ?? 0} queued. Discovery is blocked until
					Stage 1 jobs finish.
				</span>
				<button
					type="button"
					className="btn btn-sm"
					onClick={() =>
						navigate(`/projects/${encodeURIComponent(projectId)}/setup`)
					}
				>
					View Stage 1 Queue
				</button>
			</output>
		);
	}

	if (failedStage1Jobs.length === 0) return null;

	return (
		<output className="callout-amber stack-xs">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<span className="text-sm">
					<strong>{failedStage1Jobs.length} Stage 1 job(s) failed:</strong> You
					can proceed with committed sources or retry/dismiss failed jobs.
				</span>
				<button
					type="button"
					className="btn btn-sm"
					onClick={() =>
						navigate(`/projects/${encodeURIComponent(projectId)}/setup`)
					}
				>
					Stage 1 Setup
				</button>
			</div>
			{failedStage1Jobs.map((job) => {
				const { retryDisabled, needsReselect } = getJobRetryState(
					job,
					pendingUploadJobIds,
				);
				return (
					<div key={job.job_id} className="row-between text-xs">
						<span className="mono">{job.label}</span>
						<div className="row" style={{ gap: 6 }}>
							<button
								type="button"
								className="btn btn-sm btn-primary"
								disabled={retryDisabled}
								title={needsReselect ? "Re-select file to retry" : undefined}
								onClick={() => void retryStage1JobAction(projectId, job)}
							>
								{needsReselect ? "Re-select file to retry" : "Retry"}
							</button>
							<button
								type="button"
								className="btn btn-sm btn-ghost"
								onClick={() =>
									void deleteStage1JobAction(projectId, job.job_id)
								}
							>
								Dismiss
							</button>
						</div>
					</div>
				);
			})}
		</output>
	);
}

export function Stage1JobQueuePanel({
	projectId,
	locked = false,
}: Stage1JobQueuePanelProps) {
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const pendingUploadJobIds = useProjectStore((s) => s.pendingUploadJobIds);
	const retryStage1JobAction = useProjectStore((s) => s.retryStage1JobAction);
	const deleteStage1JobAction = useProjectStore((s) => s.deleteStage1JobAction);

	const jobs = stage1Queue?.jobs ?? [];
	if (!stage1Queue || jobs.length === 0) return null;

	return (
		<section
			className="panel stack-sm"
			aria-label="Stage 1 upload and OCR job queue"
		>
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<h2 className="h2-serif">Stage 1 Job Queue ({jobs.length})</h2>
				<div className="row" style={{ gap: 6 }}>
					<span className="pill pill-sal mono text-xs">
						Running: {stage1Queue.running_count}
					</span>
					<span className="pill pill-warn mono text-xs">
						Queued: {stage1Queue.queued_count}
					</span>
					{stage1Queue.failed_count > 0 && (
						<span className="pill pill-err mono text-xs">
							Failed: {stage1Queue.failed_count}
						</span>
					)}
					<span className="pill mono text-xs">
						Workers: {stage1Queue.workspace_active_count}/
						{stage1Queue.max_concurrency}
					</span>
				</div>
			</div>

			<div className="stack-xs">
				{jobs.map((job) => {
					const isActive = job.status === "QUEUED" || job.status === "RUNNING";
					const { retryDisabled, needsReselect } = getJobRetryState(
						job,
						pendingUploadJobIds,
						locked,
					);
					const pct =
						job.progress_total > 0
							? Math.min(
									100,
									Math.round((job.progress_current / job.progress_total) * 100),
								)
							: 0;

					return (
						<article key={job.job_id} className="card-subtle stack-xs">
							<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
								<div className="row" style={{ gap: 6 }}>
									<strong className="mono text-sm">{job.label}</strong>
									<span className="pill text-xs">
										{job.kind === "upload_ingest" ? "Upload" : "Local OCR"}
									</span>
									<span
										className={`pill text-xs ${STATUS_PILL_CLASS[job.status]}`}
									>
										{job.status}
									</span>
									<span className="mono text-xs text-muted">
										{job.progress_phase} · {job.progress_current}/
										{job.progress_total} ({pct}%)
									</span>
								</div>
								<div className="row" style={{ gap: 6 }}>
									{isActive ? (
										<button
											type="button"
											className="btn btn-sm"
											onClick={() =>
												void deleteStage1JobAction(projectId, job.job_id)
											}
										>
											Cancel
										</button>
									) : (
										<>
											{job.status === "FAILED" && (
												<button
													type="button"
													className="btn btn-sm btn-primary"
													disabled={retryDisabled}
													title={
														needsReselect
															? "Re-select file to retry"
															: undefined
													}
													onClick={() =>
														void retryStage1JobAction(projectId, job)
													}
												>
													{needsReselect ? "Re-select file to retry" : "Retry"}
												</button>
											)}
											<button
												type="button"
												className="btn btn-sm btn-ghost"
												onClick={() =>
													void deleteStage1JobAction(projectId, job.job_id)
												}
											>
												Dismiss
											</button>
										</>
									)}
								</div>
							</div>

							{job.waiting_for_workspace_slot && job.status === "QUEUED" && (
								<div className="text-xs text-muted">
									Queued — waiting for workspace worker slot (
									{stage1Queue.workspace_active_count}/
									{stage1Queue.max_concurrency} busy)
								</div>
							)}

							{job.status === "FAILED" && job.error && (
								<div className="banner banner-danger stack-xs" role="alert">
									<div className="text-sm">
										<strong>{job.error.title}:</strong> {job.error.detail}
									</div>
									<RemediationList problem={job.error} />
								</div>
							)}
						</article>
					);
				})}
			</div>
		</section>
	);
}

import { api, parseProblemDetails, streamStage1JobEvents } from "../api/client";
import type {
	ParsingCapabilitiesSnapshot,
	ProblemDetails,
	Stage1JobEvent,
	Stage1JobRecord,
	Stage1QueueSnapshotResp,
} from "../api/openapi";

export interface IngestionSlice {
	parsingCapabilities: ParsingCapabilitiesSnapshot | null;
	stage1Queue: Stage1QueueSnapshotResp | null;
	stage1SseConnected: boolean;
	stage1CatalogRefreshTick: number;
	stage1OcrRefreshTick: number;
	lastCompletedOcrSourceId: string | null;
	pendingUploadJobIds: string[];
	fetchParsingCapabilities: () => Promise<void>;
	startStage1Sse: (pid: string) => void;
	stopStage1Sse: () => void;
	setStage1Queue: (snap: Stage1QueueSnapshotResp | null) => void;
	registerPendingUploadFile: (jobId: string, file: File) => void;
	getPendingUploadFile: (jobId: string) => File | undefined;
	clearPendingUploadFile: (jobId: string) => void;
	retryStage1JobAction: (pid: string, job: Stage1JobRecord) => Promise<void>;
	deleteStage1JobAction: (pid: string, jobId: string) => Promise<void>;
}

const pendingUploadFiles = new Map<string, File>();
let stage1SseAc: AbortController | null = null;
let stage1SsePid: string | null = null;

const syncPendingIds = (): string[] => [...pendingUploadFiles.keys()];

function mergeStage1Snapshot(
	prev: Stage1QueueSnapshotResp | null,
	next: Stage1QueueSnapshotResp | null,
): Stage1QueueSnapshotResp | null {
	if (!next) return null;
	if (
		prev &&
		prev.project_id === next.project_id &&
		next.latest_seq < prev.latest_seq
	) {
		return prev;
	}
	return next;
}

function recomputeSnapshot(
	prev: Stage1QueueSnapshotResp | null,
	pid: string,
	jobs: Stage1JobRecord[],
	seq: number,
): Stage1QueueSnapshotResp {
	return {
		project_id: pid,
		max_concurrency: prev?.max_concurrency ?? 2,
		workspace_active_count: prev?.workspace_active_count ?? 0,
		queued_count: jobs.filter((j) => j.status === "QUEUED").length,
		running_count: jobs.filter((j) => j.status === "RUNNING").length,
		failed_count: jobs.filter((j) => j.status === "FAILED").length,
		jobs,
		latest_seq: Math.max(prev?.latest_seq ?? 0, seq),
	};
}

export function createIngestionSlice<
	S extends IngestionSlice & {
		setLastProblem?: (p: ProblemDetails | null) => void;
	},
>(
	set: (partial: Partial<S> | ((prev: S) => Partial<S>)) => void,
	get: () => S,
): IngestionSlice {
	const applyEvent = (pid: string, ev: Stage1JobEvent) => {
		if (ev.event_type === "snapshot" && ev.snapshot) {
			const nextSnapshot = ev.snapshot;
			set(
				(s) =>
					({
						stage1Queue: mergeStage1Snapshot(s.stage1Queue, nextSnapshot),
					}) as Partial<S>,
			);
			return;
		}
		if (
			(ev.event_type === "job_enqueued" || ev.event_type === "job_updated") &&
			ev.job
		) {
			const cur = get().stage1Queue;
			if (cur && cur.project_id === pid && ev.seq < cur.latest_seq) {
				return;
			}
			const updatedJob = ev.job;
			const curEntry = cur?.jobs?.find((j) => j.job_id === updatedJob.job_id);
			const justCompleted =
				updatedJob.status === "COMPLETED" && curEntry?.status !== "COMPLETED";
			if (justCompleted && pendingUploadFiles.has(updatedJob.job_id)) {
				pendingUploadFiles.delete(updatedJob.job_id);
			}
			const ocrCompleted =
				justCompleted &&
				updatedJob.kind === "ocr_local" &&
				Boolean(updatedJob.source_id);
			set((s) => {
				if (
					s.stage1Queue &&
					s.stage1Queue.project_id === pid &&
					ev.seq < s.stage1Queue.latest_seq
				) {
					return {};
				}
				const prevJobs = s.stage1Queue?.jobs ?? [];
				const hasEntry = prevJobs.some((j) => j.job_id === updatedJob.job_id);
				const nextJobs = hasEntry
					? prevJobs.map((j) =>
							j.job_id === updatedJob.job_id ? updatedJob : j,
						)
					: [...prevJobs, updatedJob];
				return {
					stage1Queue: recomputeSnapshot(s.stage1Queue, pid, nextJobs, ev.seq),
					stage1CatalogRefreshTick: justCompleted
						? s.stage1CatalogRefreshTick + 1
						: s.stage1CatalogRefreshTick,
					stage1OcrRefreshTick: ocrCompleted
						? s.stage1OcrRefreshTick + 1
						: s.stage1OcrRefreshTick,
					lastCompletedOcrSourceId: ocrCompleted
						? (updatedJob.source_id ?? s.lastCompletedOcrSourceId)
						: s.lastCompletedOcrSourceId,
					pendingUploadJobIds: syncPendingIds(),
				} as Partial<S>;
			});
			return;
		}
		if (ev.event_type === "job_removed" && ev.removed_job_id) {
			const cur = get().stage1Queue;
			if (cur && cur.project_id === pid && ev.seq < cur.latest_seq) {
				return;
			}
			const removedId = ev.removed_job_id;
			if (pendingUploadFiles.has(removedId)) {
				pendingUploadFiles.delete(removedId);
			}
			set((s) => {
				if (
					s.stage1Queue &&
					s.stage1Queue.project_id === pid &&
					ev.seq < s.stage1Queue.latest_seq
				) {
					return {};
				}
				const nextJobs = (s.stage1Queue?.jobs ?? []).filter(
					(j) => j.job_id !== removedId,
				);
				return {
					stage1Queue: recomputeSnapshot(s.stage1Queue, pid, nextJobs, ev.seq),
					pendingUploadJobIds: syncPendingIds(),
				} as Partial<S>;
			});
		}
	};

	return {
		parsingCapabilities: null,
		stage1Queue: null,
		stage1SseConnected: false,
		stage1CatalogRefreshTick: 0,
		stage1OcrRefreshTick: 0,
		lastCompletedOcrSourceId: null,
		pendingUploadJobIds: [],

		fetchParsingCapabilities: async () => {
			try {
				const doc = await api.getSystemDoctor();
				set({
					parsingCapabilities: doc.parsing_capabilities ?? null,
				} as Partial<S>);
			} catch {
				/* non-fatal capability probe */
			}
		},

		stopStage1Sse: () => {
			stage1SseAc?.abort();
			stage1SseAc = null;
			stage1SsePid = null;
			set({ stage1SseConnected: false } as Partial<S>);
		},

		startStage1Sse: (pid: string) => {
			if (!pid) return;
			if (stage1SsePid === pid && stage1SseAc && !stage1SseAc.signal.aborted) {
				return;
			}
			stage1SseAc?.abort();
			const ac = new AbortController();
			stage1SseAc = ac;
			stage1SsePid = pid;
			void api
				.getStage1Jobs(pid, ac.signal)
				.then((snap) => {
					if (!ac.signal.aborted && stage1SsePid === pid) {
						set(
							(s) =>
								({
									stage1Queue: mergeStage1Snapshot(s.stage1Queue, snap),
								}) as Partial<S>,
						);
					}
				})
				.catch(() => undefined);
			void streamStage1JobEvents({
				projectId: pid,
				getLastSeq: () => get().stage1Queue?.latest_seq ?? 0,
				signal: ac.signal,
				onEvent: (ev) => applyEvent(pid, ev),
				onConnected: (connected) => {
					if (!ac.signal.aborted && stage1SsePid === pid) {
						set({ stage1SseConnected: connected } as Partial<S>);
					}
				},
				onDisconnected: () => {
					if (!ac.signal.aborted && stage1SsePid === pid) {
						set({ stage1SseConnected: false } as Partial<S>);
					}
				},
			});
		},

		setStage1Queue: (stage1Queue) =>
			set(
				(s) =>
					({
						stage1Queue: mergeStage1Snapshot(s.stage1Queue, stage1Queue),
					}) as Partial<S>,
			),

		registerPendingUploadFile: (jobId, file) => {
			pendingUploadFiles.set(jobId, file);
			set({ pendingUploadJobIds: syncPendingIds() } as Partial<S>);
		},

		getPendingUploadFile: (jobId) => pendingUploadFiles.get(jobId),

		clearPendingUploadFile: (jobId) => {
			pendingUploadFiles.delete(jobId);
			set({ pendingUploadJobIds: syncPendingIds() } as Partial<S>);
		},

		retryStage1JobAction: async (pid, job) => {
			try {
				if (job.kind === "upload_ingest") {
					const file = pendingUploadFiles.get(job.job_id);
					if (!file) return;
					const fd = new FormData();
					fd.append("file", file);
					const next = await api.enqueueStage1Upload(pid, fd);
					pendingUploadFiles.delete(job.job_id);
					pendingUploadFiles.set(next.job_id, file);
					await api.deleteStage1Job(pid, job.job_id).catch(() => undefined);
					const snap = await api.getStage1Jobs(pid).catch(() => null);
					set(
						(s) =>
							({
								stage1Queue: snap
									? mergeStage1Snapshot(s.stage1Queue, snap)
									: s.stage1Queue,
								pendingUploadJobIds: syncPendingIds(),
							}) as Partial<S>,
					);
					return;
				}
				await api.retryStage1Job(pid, job.job_id);
				if (!get().stage1SseConnected) {
					const snap = await api.getStage1Jobs(pid).catch(() => null);
					if (snap) {
						set(
							(s) =>
								({
									stage1Queue: mergeStage1Snapshot(s.stage1Queue, snap),
								}) as Partial<S>,
						);
					}
				}
			} catch (err) {
				get().setLastProblem?.(parseProblemDetails(err));
			}
		},

		deleteStage1JobAction: async (pid, jobId) => {
			try {
				await api.deleteStage1Job(pid, jobId);
				pendingUploadFiles.delete(jobId);
				const cur = get().stage1Queue;
				const nextJobs = (cur?.jobs ?? []).filter((j) => j.job_id !== jobId);
				set({
					stage1Queue: recomputeSnapshot(
						cur,
						pid,
						nextJobs,
						cur?.latest_seq ?? 0,
					),
					pendingUploadJobIds: syncPendingIds(),
				} as Partial<S>);
			} catch (err) {
				get().setLastProblem?.(parseProblemDetails(err));
			}
		},
	};
}

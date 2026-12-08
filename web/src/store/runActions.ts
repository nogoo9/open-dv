import {
	api,
	fetchAllRunLogs,
	parseProblemDetails,
	runFailedToProblem,
	streamRunEvents,
} from "../api/client";
import {
	type CegarPolicy,
	type CertifiedVaultIR,
	type FreshnessEnvelope,
	type GuidedRunView,
	type OntologyBundleResp,
	type OntologyGlossaryResp,
	type ProblemDetails,
	type ProjectState,
	type RunControlReq,
	type RunStateResp,
	type RunStreamEvent,
	type VaultStatusResp,
	type VaultVerifyResp,
	isRunLiveStatus,
} from "../api/openapi";
import {
	type ModelingProgressState,
	analyzeStep6Batch,
	foldModelingBatch,
} from "./modelingProgressSelectors";
import { resolveCertifiedWaveId } from "./selectors";
import {
	type DiscoveryProgressState,
	analyzeStep4Batch,
	foldDiscoveryBatch,
	mergeMilestoneEvents,
} from "./visibilitySelectors";

export const SSE_RING_MAX = 2000;

export interface RunSlice {
	activeProject: ProjectState | null;
	activeStep4Run: RunStateResp | null;
	activeStep6Run: RunStateResp | null;
	activeRunPolicy: CegarPolicy;
	runOrderIds: string[];
	activeStep6OntologyRevId: string | null;
	supersededRunIds: string[];
	sseEvents: RunStreamEvent[];
	milestoneEvents: RunStreamEvent[];
	discoveryProgress: DiscoveryProgressState | null;
	modelingProgress: ModelingProgressState | null;
	visibilityRefreshTick: number;
	lastReceivedSeq: number;
	sseDisconnected: boolean;
	sseActiveRunId: string | null;
	sseBackfillActive: boolean;
	failedVerifyWaveId: string | null;
	lastProblem: ProblemDetails | null;
	guidedView: GuidedRunView | null;
	vaultIr: CertifiedVaultIR | null;
	vaultStatus: VaultStatusResp | null;
	latestFreshness: FreshnessEnvelope | null;
	glossaryState: OntologyGlossaryResp | null;
	ontologyBundle: OntologyBundleResp | null;
}

export type StoreAccessor<S extends RunSlice> = {
	get: () => S & {
		announce: (lvl: "polite" | "assertive", m: string) => void;
		refreshGlossary: (pid: string) => Promise<void>;
		bumpVisibilityRefresh: () => void;
	};
	set: (partial: Partial<S> | ((prev: S) => Partial<S>)) => void;
};

export const createHydrateRunReset = () => ({
	activeStep4Run: null as RunStateResp | null,
	activeStep6Run: null as RunStateResp | null,
	supersededRunIds: [] as string[],
	runOrderIds: [] as string[],
	activeStep6OntologyRevId: null as string | null,
	guidedView: null as GuidedRunView | null,
	sseEvents: [] as RunStreamEvent[],
	milestoneEvents: [] as RunStreamEvent[],
	discoveryProgress: null as DiscoveryProgressState | null,
	modelingProgress: null as ModelingProgressState | null,
	lastReceivedSeq: 0,
	sseDisconnected: false,
});

let sseAc: AbortController | null = null;
let verifyAc: AbortController | null = null;
let tickTimer: ReturnType<typeof setInterval> | null = null;
let explorerDebounceTimer: ReturnType<typeof setTimeout> | null = null;

function clearExplorerDebounce(): void {
	if (explorerDebounceTimer !== null) {
		clearTimeout(explorerDebounceTimer);
		explorerDebounceTimer = null;
	}
}

export function stopElapsedTicker(): void {
	if (tickTimer !== null) {
		clearInterval(tickTimer);
		tickTimer = null;
	}
}

export function mergeSseEvents(
	prev: RunStreamEvent[],
	incoming: RunStreamEvent[],
): { events: RunStreamEvent[]; lastSeq: number } {
	if (!incoming.length) return { events: prev, lastSeq: prev.at(-1)?.seq ?? 0 };
	const seen = new Set(prev.map((e) => `${e.run_id}:${e.seq}`));
	const next = [...prev];
	for (const ev of incoming) {
		const key = `${ev.run_id}:${ev.seq}`;
		if (!seen.has(key)) {
			seen.add(key);
			next.push(ev);
		}
	}
	next.sort((a, b) => a.seq - b.seq);
	const capped = next.length > SSE_RING_MAX ? next.slice(-SSE_RING_MAX) : next;
	return { events: capped, lastSeq: capped.at(-1)?.seq ?? 0 };
}

const prependRunId = (ids: string[], rid: string) =>
	ids[0] === rid ? ids : [rid, ...ids.filter((x) => x !== rid)];

export function createRunHelpers<S extends RunSlice>(acc: StoreAccessor<S>) {
	const syncTicker = () => {
		const s = acc.get();
		const live = (r: RunStateResp | null) =>
			r?.status === "RUNNING" || r?.status === "HOLD_REQUESTED";
		if (!live(s.activeStep6Run) && !live(s.activeStep4Run)) {
			stopElapsedTicker();
			return;
		}
		if (tickTimer !== null) return;
		tickTimer = setInterval(() => {
			acc.set((cur) => {
				const up = (r: RunStateResp | null) =>
					r && live(r) ? { ...r, elapsed_seconds: r.elapsed_seconds + 1 } : r;
				const n6 = up(cur.activeStep6Run);
				const n4 = up(cur.activeStep4Run);
				if (n6 === cur.activeStep6Run && n4 === cur.activeStep4Run) {
					stopElapsedTicker();
					return {};
				}
				return { activeStep6Run: n6, activeStep4Run: n4 } as Partial<S>;
			});
		}, 1000);
	};

	const applyRunState = (run: RunStateResp, ontRevId?: string | null) => {
		acc.set(
			(s) =>
				({
					activeStep4Run: run.step === "step4" ? run : s.activeStep4Run,
					activeStep6Run: run.step === "step6" ? run : s.activeStep6Run,
					activeStep6OntologyRevId:
						run.step === "step6" && ontRevId !== undefined
							? ontRevId
							: run.step === "step6" && s.activeStep6OntologyRevId === null
								? (s.activeProject?.active_ontology_rev_id ?? null)
								: s.activeStep6OntologyRevId,
					runOrderIds: prependRunId(s.runOrderIds, run.run_id),
					supersededRunIds: s.supersededRunIds.filter(
						(id) => id !== run.run_id,
					),
				}) as Partial<S>,
		);
		syncTicker();
	};

	const abortRunSse = () => {
		sseAc?.abort();
		sseAc = null;
		stopElapsedTicker();
		clearExplorerDebounce();
		acc.set({ sseActiveRunId: null } as Partial<S>);
	};

	const abortVerify = () => {
		verifyAc?.abort();
		verifyAc = null;
	};

	const refreshStep6PostFinish = (pid: string, runId: string) => {
		void Promise.all([
			api.getProject(pid),
			api.getVaultStatus(pid).catch(() => null),
			api.getGuidedView(pid, runId).catch(() => null),
		])
			.then(([p, vs, gv]) =>
				acc.set(
					(cur) =>
						({
							activeProject: p,
							vaultStatus: vs ?? cur.vaultStatus,
							latestFreshness: vs?.freshness ?? cur.latestFreshness,
							guidedView: gv ?? cur.guidedView,
							visibilityRefreshTick: cur.visibilityRefreshTick + 1,
						}) as Partial<S>,
				),
			)
			.catch(() => undefined);
	};

	const refreshStep4PostFinish = (pid: string) => {
		void Promise.all([
			api.getProject(pid),
			api.getOntologyGlossary(pid).catch(() => null),
			api.getOntologyBundle(pid).catch(() => null),
			api.getVaultStatus(pid).catch(() => null),
		])
			.then(([p, gl, ob, vs]) =>
				acc.set(
					(cur) =>
						({
							activeProject: p,
							glossaryState: gl ?? cur.glossaryState,
							ontologyBundle: ob ?? cur.ontologyBundle,
							vaultStatus: vs ?? cur.vaultStatus,
							latestFreshness: vs?.freshness ?? cur.latestFreshness,
							visibilityRefreshTick: cur.visibilityRefreshTick + 1,
						}) as Partial<S>,
				),
			)
			.catch(() => undefined);
	};

	const startRunSse = async (
		pid: string,
		runId: string,
		step: "step4" | "step6",
		opts: { backfillLogs?: boolean; initialLastSeq?: number } = {},
	) => {
		const prevRunId =
			acc.get().sseActiveRunId ?? acc.get().sseEvents[0]?.run_id ?? null;
		abortRunSse();
		const ac = new AbortController();
		sseAc = ac;
		const seedSeq = opts.initialLastSeq ?? 0;
		const runChanged = runId !== prevRunId;
		acc.set({
			sseActiveRunId: runId,
			sseDisconnected: false,
			sseBackfillActive: Boolean(opts.backfillLogs),
			lastReceivedSeq: seedSeq,
			...(runChanged ? { sseEvents: [], modelingProgress: null } : {}),
		} as Partial<S>);
		syncTicker();

		if (opts.backfillLogs) {
			try {
				const hist = await fetchAllRunLogs(pid, runId, 0, ac.signal);
				if (ac.signal.aborted) return;
				acc.set((s) => {
					const m = mergeSseEvents(s.sseEvents, hist);
					const mm = mergeMilestoneEvents(s.milestoneEvents, hist);
					return {
						sseEvents: m.events,
						milestoneEvents: mm,
						...(step === "step4"
							? {
									discoveryProgress: foldDiscoveryBatch(
										s.discoveryProgress,
										runId,
										hist,
									),
								}
							: {
									modelingProgress: foldModelingBatch(
										s.modelingProgress,
										runId,
										hist,
									),
								}),
						lastReceivedSeq: Math.max(s.lastReceivedSeq, m.lastSeq, seedSeq),
					} as Partial<S>;
				});
			} catch (e) {
				if (ac.signal.aborted) return;
				acc.set({ lastProblem: parseProblemDetails(e) } as Partial<S>);
			}
		}
		if (ac.signal.aborted) return;

		await streamRunEvents({
			projectId: pid,
			runId,
			step,
			getLastSeq: () => acc.get().lastReceivedSeq,
			signal: ac.signal,
			onEvents: (batch) => {
				let failed: RunStreamEvent | null = null;
				let completed = false;
				let holdCp = false;
				let shouldGetRun = false;
				let needsGuidedView = false;
				let refreshExplorer = false;
				for (const ev of batch) {
					if (ev.event_type === "RUN_FAILED") failed = ev;
					if (ev.event_type === "RUN_COMPLETED") completed = true;
					if (ev.event_type === "HOLD_CHECKPOINTED") holdCp = true;
				}
				if (step === "step4") {
					const cur = acc.get();
					const analysis = analyzeStep4Batch(
						cur.discoveryProgress,
						runId,
						cur.activeStep4Run?.phase ?? null,
						batch,
					);
					shouldGetRun = analysis.shouldGetRun;
					refreshExplorer = analysis.refreshExplorer;
					holdCp = holdCp || analysis.holdCp;
				} else {
					const cur = acc.get();
					const analysis = analyzeStep6Batch(
						cur.modelingProgress,
						runId,
						cur.activeStep6Run?.phase ?? null,
						batch,
					);
					shouldGetRun = analysis.needsRunRefresh;
					needsGuidedView = analysis.needsGuidedView;
					holdCp = holdCp || analysis.holdCp;
				}
				acc.set((s) => {
					const m = mergeSseEvents(s.sseEvents, batch);
					const mm = mergeMilestoneEvents(s.milestoneEvents, batch);
					return {
						sseEvents: m.events,
						milestoneEvents: mm,
						...(step === "step4"
							? {
									discoveryProgress: foldDiscoveryBatch(
										s.discoveryProgress,
										runId,
										batch,
									),
								}
							: {
									modelingProgress: foldModelingBatch(
										s.modelingProgress,
										runId,
										batch,
									),
								}),
						lastReceivedSeq: Math.max(s.lastReceivedSeq, m.lastSeq),
						...(failed
							? { lastProblem: runFailedToProblem(runId, failed.payload) }
							: {}),
					} as Partial<S>;
				});
				if (step === "step4" && refreshExplorer && !ac.signal.aborted) {
					clearExplorerDebounce();
					explorerDebounceTimer = setTimeout(() => {
						explorerDebounceTimer = null;
						if (!ac.signal.aborted) acc.get().bumpVisibilityRefresh();
					}, 1200);
				}
				if (failed) {
					stopElapsedTicker();
					acc.get().announce("assertive", `Run ${runId} failed.`);
				}
				if (completed && step === "step6") {
					acc.set({ failedVerifyWaveId: null } as Partial<S>);
				}
				if (shouldGetRun && !ac.signal.aborted) {
					void api
						.getRun(pid, runId, ac.signal)
						.then((st) => {
							if (ac.signal.aborted) return;
							applyRunState(st);
							if (
								step === "step6" &&
								(holdCp ||
									needsGuidedView ||
									st.status === "HOLD_CHECKPOINTED" ||
									st.status === "UNCERTIFIED_DRAFT" ||
									st.status === "COMPLETED")
							) {
								void api
									.getGuidedView(pid, runId, ac.signal)
									.then((gv) => {
										if (!ac.signal.aborted)
											acc.set({ guidedView: gv } as Partial<S>);
									})
									.catch(() => undefined);
							}
							if (st.status === "COMPLETED") {
								if (step === "step6") {
									refreshStep6PostFinish(pid, runId);
								} else {
									clearExplorerDebounce();
									refreshStep4PostFinish(pid);
								}
							} else if (
								step === "step4" &&
								(holdCp || st.status === "HOLD_CHECKPOINTED")
							) {
								clearExplorerDebounce();
								void acc.get().refreshGlossary(pid);
								acc.get().bumpVisibilityRefresh();
							}
						})
						.catch(() => undefined);
				} else if (step === "step6" && needsGuidedView && !ac.signal.aborted) {
					void api
						.getGuidedView(pid, runId, ac.signal)
						.then((gv) => {
							if (!ac.signal.aborted) acc.set({ guidedView: gv } as Partial<S>);
						})
						.catch(() => undefined);
				}
			},
			onReconciledState: (st) => {
				applyRunState(st);
				if (
					step === "step6" &&
					(st.status === "HOLD_CHECKPOINTED" ||
						st.status === "UNCERTIFIED_DRAFT")
				) {
					void api
						.getGuidedView(pid, runId, ac.signal)
						.then((gv) => {
							if (!ac.signal.aborted) acc.set({ guidedView: gv } as Partial<S>);
						})
						.catch(() => undefined);
				} else if (
					step === "step4" &&
					(st.status === "HOLD_CHECKPOINTED" || st.status === "COMPLETED")
				) {
					clearExplorerDebounce();
					void acc.get().refreshGlossary(pid);
					acc.get().bumpVisibilityRefresh();
				}
			},
			onDisconnected: () => {
				stopElapsedTicker();
				acc.set({ sseDisconnected: true, sseActiveRunId: null } as Partial<S>);
			},
		});
	};

	const runControlAction = async (
		step: "step4" | "step6",
		runId: string,
		req: RunControlReq,
	): Promise<RunStateResp> => {
		const pid = acc.get().activeProject?.project_id;
		if (!pid) throw new Error("No active project.");
		const resp =
			step === "step4"
				? await api.controlOntologyRun(pid, runId, req)
				: await api.controlVaultRun(pid, runId, req);
		applyRunState(resp);
		if (!isRunLiveStatus(resp.status)) {
			const s = acc.get();
			const needLogs = s.sseBackfillActive && s.lastReceivedSeq < resp.last_seq;
			abortRunSse();
			if (needLogs) {
				try {
					const missed = await fetchAllRunLogs(pid, runId, s.lastReceivedSeq);
					acc.set((cur) => {
						const m = mergeSseEvents(cur.sseEvents, missed);
						const mm = mergeMilestoneEvents(cur.milestoneEvents, missed);
						return {
							sseEvents: m.events,
							milestoneEvents: mm,
							lastReceivedSeq: Math.max(cur.lastReceivedSeq, m.lastSeq),
						} as Partial<S>;
					});
				} catch {
					/* ignore backfill failure */
				}
			}
			if (step === "step6") {
				if (resp.status === "COMPLETED" || req.action === "accept-best") {
					acc.set({ failedVerifyWaveId: null } as Partial<S>);
					refreshStep6PostFinish(pid, runId);
				} else {
					void api
						.getGuidedView(pid, runId)
						.then((gv) => acc.set({ guidedView: gv } as Partial<S>))
						.catch(() => undefined);
				}
			}
		} else if (acc.get().sseActiveRunId !== runId) {
			void startRunSse(pid, runId, step, {
				backfillLogs: acc.get().sseBackfillActive,
				initialLastSeq: Math.max(acc.get().lastReceivedSeq, resp.last_seq),
			});
		}
		return resp;
	};

	const verifyVaultAction = async (pid: string): Promise<VaultVerifyResp> => {
		abortVerify();
		const ac = new AbortController();
		verifyAc = ac;
		try {
			const resp = await api.verifyVault(pid, ac.signal);
			if (!ac.signal.aborted) {
				const p = acc.get().activeProject;
				const wave = resolveCertifiedWaveId(p, acc.get().vaultIr);
				acc.set({
					failedVerifyWaveId: resp.passed ? null : wave,
				} as Partial<S>);
			}
			return resp;
		} catch (e) {
			if (!ac.signal.aborted)
				acc.set({ lastProblem: parseProblemDetails(e) } as Partial<S>);
			throw e;
		}
	};

	const hydrateRuns = (
		pid: string,
		proj: ProjectState,
		runList: RunStateResp[],
	) => {
		const step4Run = runList.find((r) => r.step === "step4") ?? null;
		const step6Run = runList.find((r) => r.step === "step6") ?? null;
		acc.set({
			activeStep4Run: step4Run,
			activeStep6Run: step6Run,
			activeRunPolicy: proj.settings_snapshot.cegar_policy,
			runOrderIds: runList.map((r) => r.run_id),
			activeStep6OntologyRevId: proj.active_ontology_rev_id ?? null,
		} as Partial<S>);
		syncTicker();
		if (step6Run && isRunLiveStatus(step6Run.status)) {
			void startRunSse(pid, step6Run.run_id, "step6", {
				backfillLogs: true,
				initialLastSeq: 0,
			});
		} else if (step4Run && isRunLiveStatus(step4Run.status)) {
			void startRunSse(pid, step4Run.run_id, "step4", {
				backfillLogs: true,
				initialLastSeq: 0,
			});
		}
		if (
			step6Run &&
			(step6Run.status === "HOLD_CHECKPOINTED" ||
				step6Run.status === "UNCERTIFIED_DRAFT")
		) {
			void api
				.getGuidedView(pid, step6Run.run_id)
				.then((gv) => {
					if (acc.get().activeStep6Run?.run_id === step6Run.run_id) {
						acc.set({ guidedView: gv } as Partial<S>);
					}
				})
				.catch(() => undefined);
		}
	};

	const resumeAfterGlossaryApproval = async (
		pid: string,
		resumedRunId: string,
	): Promise<void> => {
		abortRunSse();
		const [run] = await Promise.all([
			api.getRun(pid, resumedRunId),
			acc.get().refreshGlossary(pid),
		]);
		applyRunState(run);
		acc.get().bumpVisibilityRefresh();
		void startRunSse(pid, resumedRunId, "step4", {
			backfillLogs: true,
			initialLastSeq: 0,
		});
	};

	return {
		syncTicker,
		applyRunState,
		abortRunSse,
		abortVerify,
		startRunSse,
		hydrateRuns,
		resumeAfterGlossaryApproval,
		runControlAction,
		verifyVaultAction,
	};
}

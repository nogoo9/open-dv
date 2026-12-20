import { api } from "../api/client";
import type {
	ColumnExclusionSpec,
	DeltaSynthesisPlan,
	FreshnessEnvelope,
	HorizonCriticVerdict,
	ModelingProgressPayload,
	MountedContractSummaryResp,
	MountedEntityContractSpec,
	OntologyGlossaryResp,
	ProblemDetails,
	ProjectMountUpgradeReq,
	ProofScopeEnum,
	RunStreamEvent,
	VaultStatusResp,
} from "../api/openapi";
import type { ModelingProgressState } from "./modelingProgressSelectors";
import type { OntologyEditorState } from "./selectors";
import type { DiscoveryProgressState, DrawerKind } from "./visibilitySelectors";

export type { ModelingProgressState } from "./modelingProgressSelectors";
export type { DiscoveryProgressState } from "./visibilitySelectors";
export type {
	DeltaSynthesisPlan,
	HorizonCriticVerdict,
	ModelingProgressPayload,
	ProofScopeEnum,
};

export const VISIBILITY_RESET_PATCH = {
	stage1QueueActiveDetail: null as ProblemDetails | null,
	accountabilityDrawerOpen: false,
	mountedContracts: [] as MountedContractSummaryResp[],
};

export interface VisibilitySlice {
	lastWorkspaceUrl: string;
	drawerOpen: DrawerKind;
	glossaryState: OntologyGlossaryResp | null;
	vaultStatus: VaultStatusResp | null;
	mountedContracts: MountedContractSummaryResp[];
	latestFreshness: FreshnessEnvelope | null;
	milestoneEvents: RunStreamEvent[];
	discoveryProgress: DiscoveryProgressState | null;
	modelingProgress: ModelingProgressState | null;
	visibilityRefreshTick: number;
	stage1QueueActiveDetail: ProblemDetails | null;
	accountabilityDrawerOpen: boolean;
	setDrawerOpen: (drawer: DrawerKind) => void;
	setLastWorkspaceUrl: (url: string) => void;
	setLatestFreshness: (freshness: FreshnessEnvelope | null) => void;
	bumpVisibilityRefresh: () => void;
	refreshGlossary: (pid: string) => Promise<void>;
	refreshVaultStatus: (pid: string) => Promise<void>;
	refreshMountedContracts: (pid: string, signal?: AbortSignal) => Promise<void>;
	upgradeMountedContractAction: (
		pid: string,
		body?: ProjectMountUpgradeReq,
		signal?: AbortSignal,
	) => Promise<MountedEntityContractSpec[]>;
	setStage1QueueActiveDetail: (detail: ProblemDetails | null) => void;
	setAccountabilityDrawerOpen: (open: boolean) => void;
	setConfirmedExclusions: (exclusions: ColumnExclusionSpec[]) => void;
	setSelectedConceptAndAttr: (
		conceptUri: string | null,
		attributeName?: string | null,
	) => void;
}

export function createVisibilitySlice<
	S extends VisibilitySlice & {
		ontologyState: OntologyEditorState;
		activeProject?: { project_id: string } | null;
	},
>(
	set: (partial: Partial<S> | ((prev: S) => Partial<S>)) => void,
	get: () => S,
): VisibilitySlice {
	return {
		lastWorkspaceUrl: "/",
		drawerOpen: null,
		glossaryState: null,
		vaultStatus: null,
		mountedContracts: [],
		latestFreshness: null,
		milestoneEvents: [],
		discoveryProgress: null,
		modelingProgress: null,
		visibilityRefreshTick: 0,
		stage1QueueActiveDetail: null,
		accountabilityDrawerOpen: false,
		setDrawerOpen: (drawerOpen) => set({ drawerOpen } as Partial<S>),
		setLastWorkspaceUrl: (lastWorkspaceUrl) =>
			set({ lastWorkspaceUrl } as Partial<S>),
		setLatestFreshness: (latestFreshness) =>
			set({ latestFreshness } as Partial<S>),
		bumpVisibilityRefresh: () =>
			set(
				(s) =>
					({
						visibilityRefreshTick: s.visibilityRefreshTick + 1,
					}) as Partial<S>,
			),
		setStage1QueueActiveDetail: (stage1QueueActiveDetail) =>
			set({ stage1QueueActiveDetail } as Partial<S>),
		setAccountabilityDrawerOpen: (accountabilityDrawerOpen) =>
			set({ accountabilityDrawerOpen } as Partial<S>),
		setConfirmedExclusions: (confirmedExclusions) =>
			set(
				(s) =>
					({
						ontologyState: {
							...s.ontologyState,
							confirmedExclusions,
						},
					}) as Partial<S>,
			),
		setSelectedConceptAndAttr: (selectedConceptUri, attributeName = null) =>
			set(
				(s) =>
					({
						ontologyState: {
							...s.ontologyState,
							selectedConceptUri,
							selectedAttributeName: attributeName ?? null,
						},
					}) as Partial<S>,
			),
		refreshGlossary: async (pid) => {
			if (!pid) return;
			try {
				const data = await api.getOntologyGlossary(pid);
				if (get()) {
					set({ glossaryState: data } as Partial<S>);
				}
			} catch {
				/* non-fatal status refresh */
			}
		},
		refreshVaultStatus: async (pid) => {
			if (!pid) return;
			try {
				const data = await api.getVaultStatus(pid);
				if (data && (data.project_id || data.freshness)) {
					set({
						vaultStatus: data,
						latestFreshness: data.freshness ?? get().latestFreshness,
					} as Partial<S>);
				}
			} catch {
				/* non-fatal status refresh */
			}
		},
		refreshMountedContracts: async (pid, signal) => {
			if (!pid) return;
			try {
				const list = await api.listMountedContracts(pid, {}, signal);
				if (
					signal?.aborted ||
					get().activeProject?.project_id !== pid ||
					!Array.isArray(list)
				) {
					return;
				}
				set({ mountedContracts: list } as Partial<S>);
			} catch {
				/* non-fatal status refresh */
			}
		},
		upgradeMountedContractAction: async (pid, body = {}, signal) => {
			const upgraded = await api.upgradeMountedContract(pid, body, signal);
			if (signal?.aborted || get().activeProject?.project_id !== pid) {
				return upgraded;
			}
			const refreshed = await api
				.listMountedContracts(pid, {}, signal)
				.catch(() => null);
			if (
				!signal?.aborted &&
				get().activeProject?.project_id === pid &&
				Array.isArray(refreshed)
			) {
				set({ mountedContracts: refreshed } as Partial<S>);
			}
			return upgraded;
		},
	};
}

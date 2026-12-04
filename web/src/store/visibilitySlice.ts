import { api } from "../api/client";
import type {
	FreshnessEnvelope,
	OntologyGlossaryResp,
	RunStreamEvent,
	VaultStatusResp,
} from "../api/openapi";
import type { DrawerKind } from "./visibilitySelectors";

export interface VisibilitySlice {
	lastWorkspaceUrl: string;
	drawerOpen: DrawerKind;
	glossaryState: OntologyGlossaryResp | null;
	vaultStatus: VaultStatusResp | null;
	latestFreshness: FreshnessEnvelope | null;
	milestoneEvents: RunStreamEvent[];
	visibilityRefreshTick: number;
	setDrawerOpen: (drawer: DrawerKind) => void;
	setLastWorkspaceUrl: (url: string) => void;
	setLatestFreshness: (freshness: FreshnessEnvelope | null) => void;
	bumpVisibilityRefresh: () => void;
	refreshGlossary: (pid: string) => Promise<void>;
	refreshVaultStatus: (pid: string) => Promise<void>;
}

export function createVisibilitySlice<S extends VisibilitySlice>(
	set: (partial: Partial<S> | ((prev: S) => Partial<S>)) => void,
	get: () => S,
): VisibilitySlice {
	return {
		lastWorkspaceUrl: "/",
		drawerOpen: null,
		glossaryState: null,
		vaultStatus: null,
		latestFreshness: null,
		milestoneEvents: [],
		visibilityRefreshTick: 0,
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
				set({
					vaultStatus: data,
					latestFreshness: data.freshness ?? get().latestFreshness,
				} as Partial<S>);
			} catch {
				/* non-fatal status refresh */
			}
		},
	};
}

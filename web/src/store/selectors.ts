import {
	CEGAR_POLICY_DEFAULTS,
	type CegarPolicy,
	type ColumnExclusionSpec,
	type DocumentMap,
	type GraphAOntology,
	isRunLiveStatus,
	type OntologyBundleResp,
	type OntologyDelta,
	type OntologyValidationResp,
	type ProjectState,
	type ReadinessResponse,
	type RunStateResp,
	type SourceSummary,
	STEP4_DEFAULT_BUDGET,
	type WaveRecord,
	type WorkspaceSettings,
} from "../api/openapi";
import {
	buildWorkspaceSwitcherUrl,
	isGuideTransition,
	type ParsedRoute,
	parseWorkspaceRoute,
} from "./visibilitySelectors";

export * from "./visibilitySelectors";

export interface OntologyEditorState {
	draftChannel: "clean" | "operations" | "yaml_text";
	base_revision_id: string | null;
	baseWorkingOntology: GraphAOntology | null;
	baseYamlText: string;
	yamlText: string;
	pendingOps: OntologyDelta[];
	committedProposalIds: string[];
	dismissedProposalIds: string[];
	confirmedExclusions: ColumnExclusionSpec[];
	selectedConceptUri: string | null;
	selectedAttributeName: string | null;
	workingOntology: GraphAOntology | null;
	dirty: boolean;
	conflictHeadRevisionId: string | null;
	conflictServerOntology: OntologyBundleResp | null;
	conflictServerYaml: string | null;
	validationResp: OntologyValidationResp | null;
}

export interface DirtyFlags {
	step2Secret: boolean;
	step3Scan: boolean;
	step4HoldAnswers: boolean;
	step5Waivers: boolean;
	step6Decisions: boolean;
	settings: boolean;
}

export interface EffectiveBudgetView {
	mode: "idle" | "settings" | "run" | "projection";
	label: string;
	runId: string | null;
	step: "step4" | "step6" | null;
	turns: number;
	tokens: number;
	elapsed_seconds: number;
	max_turns: number;
	max_tokens: number;
	timeout_seconds: number;
	snapshotOverride: boolean;
	exceededTurns: boolean;
	exceededTokens: boolean;
	exceededTimeout: boolean;
	anyExceeded: boolean;
	isLive: boolean;
}

export interface ReadinessPillView {
	label: "Action Needed" | "Steward Review" | "Unverified" | "Ready";
	tone: "danger" | "warn" | "ok";
	detailLabel: string;
	reasons: string[];
}

const EXEMPT_QUERY_KEYS = new Set([
	"mode",
	"sub",
	"view",
	"tab",
	"doc",
	"zone",
	"layer",
	"cluster",
	"q",
	"offset",
	"limit",
	"wave_id",
	"wave_only",
	"dialect",
	"source_origin",
	"grounding",
	"tier",
	"locked",
	"status",
	"gate",
	"category",
	"entity",
	"focus_entity",
	"decision",
	"kind",
	"domain",
	"severity",
	"pillar",
]);

export const createInitialOntologyState = (): OntologyEditorState => ({
	draftChannel: "clean",
	base_revision_id: null,
	baseWorkingOntology: null,
	baseYamlText: "",
	yamlText: "",
	pendingOps: [],
	committedProposalIds: [],
	dismissedProposalIds: [],
	confirmedExclusions: [],
	selectedConceptUri: null,
	selectedAttributeName: null,
	workingOntology: null,
	dirty: false,
	conflictHeadRevisionId: null,
	conflictServerOntology: null,
	conflictServerYaml: null,
	validationResp: null,
});

export const createInitialDirtyFlags = (): DirtyFlags => ({
	step2Secret: false,
	step3Scan: false,
	step4HoldAnswers: false,
	step5Waivers: false,
	step6Decisions: false,
	settings: false,
});

export const parseAppRoute = (pathname: string, search = ""): ParsedRoute =>
	parseWorkspaceRoute(pathname, search);

export const resolveRouteTargetUrl = (
	r: ParsedRoute,
	fallbackPid: string | null,
): string => {
	if (!r.bareLegacyTarget || !fallbackPid) return r.normalizedUrl;
	const qs = r.query.toString();
	return `/projects/${encodeURIComponent(fallbackPid)}/${r.bareLegacyTarget}${qs ? `?${qs}` : ""}`;
};

export const isStoreDirty = (d: DirtyFlags, o: OntologyEditorState): boolean =>
	o.dirty ||
	o.draftChannel !== "clean" ||
	o.pendingOps.length > 0 ||
	o.committedProposalIds.length > 0 ||
	o.dismissedProposalIds.length > 0 ||
	o.confirmedExclusions.length > 0 ||
	d.step2Secret ||
	d.step3Scan ||
	d.step4HoldAnswers ||
	d.step5Waivers ||
	d.step6Decisions ||
	d.settings;

/** Avoid double-counting accepted staged candidates alongside their queued ops. */
export const countUnsavedOntologyEdits = (o: OntologyEditorState): number =>
	(o.pendingOps.length > 0
		? o.pendingOps.length
		: o.committedProposalIds.length) +
	o.dismissedProposalIds.length +
	o.confirmedExclusions.length;

export const resetOntologyEditorState = (
	prev: OntologyEditorState,
): OntologyEditorState => ({
	...createInitialOntologyState(),
	base_revision_id: prev.base_revision_id,
	baseWorkingOntology: prev.baseWorkingOntology,
	workingOntology: prev.baseWorkingOntology,
	baseYamlText: prev.baseYamlText,
	yamlText: prev.baseYamlText,
});

export const buildSwitcherTargetUrl = (
	currentUrl: string,
	newId: string,
): string => buildWorkspaceSwitcherUrl(currentUrl, newId);

export function isExemptIntraRouteChange(
	fromUrl: string,
	toUrl: string,
): boolean {
	if (isGuideTransition(fromUrl, toUrl)) return true;
	const rawA = new URL(fromUrl, "http://localhost");
	const rawB = new URL(toUrl, "http://localhost");
	const routeA = parseWorkspaceRoute(rawA.pathname, rawA.search);
	const routeB = parseWorkspaceRoute(rawB.pathname, rawB.search);
	const a = new URL(routeA.normalizedUrl, "http://localhost");
	const b = new URL(routeB.normalizedUrl, "http://localhost");
	if (a.pathname !== b.pathname) return false;
	for (const k of new Set([
		...a.searchParams.keys(),
		...b.searchParams.keys(),
	])) {
		if (
			a.searchParams.get(k) !== b.searchParams.get(k) &&
			!EXEMPT_QUERY_KEYS.has(k)
		)
			return false;
	}
	return true;
}

export interface BudgetSelectorInput {
	settings: WorkspaceSettings | null;
	activeProject: ProjectState | null;
	activeStep4Run: RunStateResp | null;
	activeStep6Run: RunStateResp | null;
	activeRunPolicy: CegarPolicy;
	runOrderIds: string[];
	activeStep6OntologyRevId: string | null;
	supersededRunIds: string[];
}

const isStep6Current = (s: BudgetSelectorInput) => {
	if (!s.activeStep6Run || s.supersededRunIds.includes(s.activeStep6Run.run_id))
		return false;
	const rev = s.activeProject?.active_ontology_rev_id ?? null;
	return (
		s.activeStep6OntologyRevId === null ||
		rev === null ||
		s.activeStep6OntologyRevId === rev
	);
};

const isStep4Valid = (s: BudgetSelectorInput) =>
	s.activeStep4Run && !s.supersededRunIds.includes(s.activeStep4Run.run_id)
		? s.activeStep4Run
		: null;

const isNewer = (a: RunStateResp, b: RunStateResp, order: string[]) => {
	const ia = order.indexOf(a.run_id);
	const ib = order.indexOf(b.run_id);
	return ia !== -1 && (ib === -1 || ia < ib);
};

function projectRun(
	s: BudgetSelectorInput,
	run: RunStateResp | null,
	def: { max_turns: number; max_tokens: number; timeout_seconds: number },
	stepHint: "step4" | "step6",
): EffectiveBudgetView {
	const snap = s.activeProject?.settings_snapshot;
	const ws = s.activeProject ? null : s.settings;
	const max_turns =
		run?.effective_max_turns ??
		snap?.max_turns ??
		ws?.max_turns ??
		def.max_turns;
	const max_tokens =
		run?.effective_max_tokens ??
		snap?.max_tokens ??
		ws?.max_tokens ??
		def.max_tokens;
	const timeout_seconds =
		run?.effective_timeout_seconds ??
		snap?.timeout_seconds ??
		ws?.timeout_seconds ??
		def.timeout_seconds;
	const turns = run?.budget_turns_used ?? 0;
	const tokens = run?.budget_tokens_used ?? 0;
	const elapsed_seconds = run?.elapsed_seconds ?? 0;
	const exceededTurns = max_turns > 0 && turns > max_turns;
	const exceededTokens = max_tokens > 0 && tokens > max_tokens;
	const exceededTimeout =
		timeout_seconds > 0 && elapsed_seconds > timeout_seconds;
	return {
		mode: run ? "run" : "projection",
		label: run
			? `${run.step.toUpperCase()} ${run.status}`
			: `${stepHint.toUpperCase()} Budget`,
		runId: run?.run_id ?? null,
		step: run?.step ?? stepHint,
		turns,
		tokens,
		elapsed_seconds,
		max_turns,
		max_tokens,
		timeout_seconds,
		snapshotOverride: Boolean(
			snap &&
				(snap.max_turns != null ||
					snap.max_tokens != null ||
					snap.timeout_seconds != null),
		),
		exceededTurns,
		exceededTokens,
		exceededTimeout,
		anyExceeded: exceededTurns || exceededTokens || exceededTimeout,
		isLive: isRunLiveStatus(run?.status),
	};
}

export function resolveEffectiveBudget(
	s: BudgetSelectorInput,
	pathname: string,
	search = "",
): EffectiveBudgetView {
	const route = parseAppRoute(pathname, search);
	const polCaps = CEGAR_POLICY_DEFAULTS[s.activeRunPolicy];

	if (route.kind === "settings") {
		const ws = s.settings;
		const wsPol = CEGAR_POLICY_DEFAULTS[ws?.cegar_policy ?? s.activeRunPolicy];
		return {
			mode: "settings",
			label: "Default",
			runId: null,
			step: null,
			turns: 0,
			tokens: 0,
			elapsed_seconds: 0,
			max_turns: ws?.max_turns ?? wsPol.max_turns,
			max_tokens: ws?.max_tokens ?? wsPol.max_tokens,
			timeout_seconds: ws?.timeout_seconds ?? wsPol.timeout_seconds,
			snapshotOverride: false,
			exceededTurns: false,
			exceededTokens: false,
			exceededTimeout: false,
			anyExceeded: false,
			isLive: false,
		};
	}

	const live = isRunLiveStatus(s.activeStep6Run?.status)
		? s.activeStep6Run
		: isRunLiveStatus(s.activeStep4Run?.status)
			? s.activeStep4Run
			: null;
	if (live) {
		return projectRun(
			s,
			live,
			live.step === "step4"
				? STEP4_DEFAULT_BUDGET
				: CEGAR_POLICY_DEFAULTS[live.policy ?? s.activeRunPolicy],
			live.step,
		);
	}

	if (
		route.kind === "home" ||
		route.kind === "guide" ||
		route.kind === "hub" ||
		(route.kind === "stage" && route.stage === "setup") ||
		(route.kind === "step" && route.step === 1)
	) {
		return {
			mode: "idle",
			label: "Budget: Idle · 0 active runs",
			runId: null,
			step: null,
			turns: 0,
			tokens: 0,
			elapsed_seconds: 0,
			max_turns: 0,
			max_tokens: 0,
			timeout_seconds: 0,
			snapshotOverride: false,
			exceededTurns: false,
			exceededTokens: false,
			exceededTimeout: false,
			anyExceeded: false,
			isLive: false,
		};
	}
	const s4 = isStep4Valid(s);
	const s6 = isStep6Current(s) ? s.activeStep6Run : null;
	if (
		(route.kind === "stage" && route.stage === "concepts") ||
		(route.kind === "step" && route.step === 4)
	)
		return projectRun(s, s4, STEP4_DEFAULT_BUDGET, "step4");
	if (
		(route.kind === "stage" && route.stage === "vault") ||
		(route.kind === "step" && route.step === 6)
	) {
		return projectRun(
			s,
			s6,
			CEGAR_POLICY_DEFAULTS[s6?.policy ?? s.activeRunPolicy],
			"step6",
		);
	}
	const chosen =
		s4 && s6 ? (isNewer(s4, s6, s.runOrderIds) ? s4 : s6) : (s6 ?? s4);
	if (chosen) {
		return projectRun(
			s,
			chosen,
			chosen.step === "step4"
				? STEP4_DEFAULT_BUDGET
				: CEGAR_POLICY_DEFAULTS[chosen.policy ?? s.activeRunPolicy],
			chosen.step,
		);
	}
	return projectRun(s, null, polCaps, "step6");
}

export interface ReadinessInput extends BudgetSelectorInput {
	healthOk: boolean;
	sources: SourceSummary[];
	missingSecretRefs: string[];
	documentMaps: DocumentMap[];
	ontologyBundle: OntologyBundleResp | null;
	ontologyState: OntologyEditorState;
	hiddenProposalIds: string[];
	readiness?: ReadinessResponse | null;
}

export function deriveReadinessPill(s: ReadinessInput): ReadinessPillView {
	const reasons: string[] = [];
	if (!s.healthOk) reasons.push("Server health degraded");
	if (
		s.missingSecretRefs.length > 0 ||
		s.sources.some(
			(x) =>
				x.status === "NEEDS_LOCAL_SECRET_BINDING" ||
				x.status === "METADATA_ONLY_BINARY_ABSENT",
		)
	) {
		reasons.push("Sources require secret binding or local files");
	}
	const s4 = isStep4Valid(s);
	const s6 = isStep6Current(s) ? s.activeStep6Run : null;
	const latest =
		s4 && s6 ? (isNewer(s4, s6, s.runOrderIds) ? s4 : s6) : (s6 ?? s4);
	if (latest?.status === "FAILED")
		reasons.push(`Latest run ${latest.run_id} failed`);

	const prov =
		s.activeProject?.settings_snapshot.harness_provider ??
		s.settings?.harness_provider ??
		null;
	const provRec = prov
		? s.readiness?.providers.find((p) => p.provider === prov)
		: undefined;
	if (
		provRec &&
		(provRec.status === "MISSING_PREREQ" || provRec.status === "AUTH_FAILED")
	) {
		reasons.push(
			provRec.remediation?.summary ||
				provRec.last_auth_error_summary ||
				(provRec.missing_prereqs?.length
					? `Harness ${prov} missing: ${provRec.missing_prereqs.join(", ")}`
					: `Harness ${prov} (${provRec.status})`),
		);
	}
	const fmt = (label: ReadinessPillView["label"]): ReadinessPillView => ({
		label,
		tone:
			label === "Action Needed" ? "danger" : label === "Ready" ? "ok" : "warn",
		detailLabel: prov ? `${label} · ${prov}` : label,
		reasons,
	});
	if (reasons.length > 0) return fmt("Action Needed");

	for (const r of [s6, s4]) {
		if (
			r &&
			(r.status === "HOLD_CHECKPOINTED" ||
				r.status === "UNCERTIFIED_DRAFT" ||
				r.status === "HOLD_REQUESTED")
		) {
			reasons.push(`Run ${r.run_id} requires steward attention (${r.status})`);
		}
	}
	if (
		s.documentMaps.some((d) =>
			d.pages?.some(
				(p) =>
					p.is_scanned_or_low_density &&
					!(d.approved_scan_pages ?? []).includes(p.page_number),
			),
		)
	) {
		reasons.push("Scanned document pages awaiting approval");
	}
	if (
		s.ontologyBundle?.staged_candidates?.some((c) => c.status === "QUARANTINED")
	) {
		reasons.push("Quarantined ontology candidates require review");
	}
	if (
		s.ontologyBundle?.ontology_proposals?.some(
			(p) =>
				p.status === "PENDING_STEWARD" &&
				!s.hiddenProposalIds.includes(p.proposal_id) &&
				!s.ontologyState.committedProposalIds.includes(p.proposal_id) &&
				!s.ontologyState.dismissedProposalIds.includes(p.proposal_id),
		)
	) {
		reasons.push("Pending alignment proposals in Step 5");
	}
	if (reasons.length > 0) return fmt("Steward Review");
	if (provRec?.status === "CONFIGURED_UNVERIFIED") {
		reasons.push(`Harness provider ${prov} is configured but unverified`);
		return fmt("Unverified");
	}
	return fmt("Ready");
}

export function resolveCertifiedWaveId(
	proj: ProjectState | null,
	vaultIr: { wave_number?: number } | null | undefined,
	waves: readonly WaveRecord[] = [],
): string | null {
	if (!proj) return null;
	if (waves.length > 0) {
		const openWave = proj.open_wave_id
			? waves.find((w) => w.wave_id === proj.open_wave_id)
			: undefined;
		if (openWave?.active_vault_ir_rev_id) return openWave.wave_id;
		const sealedWave = proj.latest_sealed_wave_id
			? waves.find((w) => w.wave_id === proj.latest_sealed_wave_id)
			: undefined;
		if (sealedWave?.active_vault_ir_rev_id) return sealedWave.wave_id;
		if (vaultIr?.wave_number != null) {
			const byNum = waves.find(
				(w) =>
					w.wave_number === vaultIr.wave_number && w.active_vault_ir_rev_id,
			);
			if (byNum) return byNum.wave_id;
		}
		return proj.open_wave_id ?? proj.latest_sealed_wave_id ?? null;
	}
	if (!proj.open_wave_id) return proj.latest_sealed_wave_id ?? null;
	if (proj.latest_sealed_wave_id && vaultIr?.wave_number != null) {
		const irWaveId = `wave-${vaultIr.wave_number}`;
		if (proj.open_wave_id === irWaveId) return proj.open_wave_id;
		if (proj.latest_sealed_wave_id === irWaveId)
			return proj.latest_sealed_wave_id;
	}
	return proj.open_wave_id ?? proj.latest_sealed_wave_id ?? null;
}

export function deriveStep7Gate(s: {
	activeProject: ProjectState | null;
	vaultIr?: unknown;
	activeStep6Run: RunStateResp | null;
	activeStep6OntologyRevId: string | null;
	supersededRunIds: string[];
	failedVerifyWaveId: string | null;
}): { unlocked: boolean; reason: string | null } {
	if (!s.activeProject?.active_vault_ir_rev_id)
		return {
			unlocked: false,
			reason: "No certified vault wave available yet.",
		};
	if (
		s.activeStep6Run?.status === "FAILED" &&
		!s.supersededRunIds.includes(s.activeStep6Run.run_id) &&
		(s.activeStep6OntologyRevId === null ||
			s.activeStep6OntologyRevId === s.activeProject.active_ontology_rev_id)
	) {
		return { unlocked: false, reason: "Latest Step 6 run failed." };
	}
	const curWave = resolveCertifiedWaveId(
		s.activeProject,
		s.vaultIr as { wave_number?: number } | null,
	);
	if (curWave && s.failedVerifyWaveId === curWave)
		return {
			unlocked: false,
			reason: `Verify Vault failed on ${curWave}.`,
		};
	return { unlocked: true, reason: null };
}

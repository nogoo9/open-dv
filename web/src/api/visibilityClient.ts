import {
	buildApiRoute as br,
	type ProjectSettingsPatchReq,
	type ProjectState,
	API_ROUTES as R,
} from "./openapi";
import type * as T from "./visibilityTypes";

type S = AbortSignal;
type Q = Record<string, string | number | boolean | string[] | undefined>;
type ReqFn = <Out>(
	url: string,
	o?: {
		method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
		body?: unknown;
		signal?: S;
		query?: Q;
		responseType?: "json" | "text" | "blob" | "void";
		headers?: Record<string, string>;
	},
) => Promise<Out>;

export type TablesIndexPageQuery = {
	q?: string;
	source_id?: string;
	cluster?: string;
	limit?: number;
	offset?: number;
};
export type ConceptListQuery = {
	layer?: "committed" | "staged" | "all";
	q?: string;
	cluster?: string;
	source_origin?: "structured" | "unstructured" | "mixed";
	grounding?: "fibo" | "glossary" | "inferred" | "mixed";
	tier?: string;
	locked?: boolean;
	limit?: number;
	offset?: number;
};
export type VaultEntitiesQuery = {
	wave_id?: string;
	zone?: "Z0" | "Z1" | "Z2" | "Z3" | "Z4";
	role?: string;
	cluster?: string;
	q?: string;
	wave_only?: boolean;
	lod_center?: string;
	lod_hops?: number;
	limit?: number;
	offset?: number;
};
export type AccountabilityQuery = {
	wave_id?: string;
	table_id?: string;
	status?: string;
	search?: string;
	limit?: number;
	offset?: number;
	max_inline_bytes?: number;
};
export type VaultLineageQuery = {
	focus_entity?: string;
	q?: string;
	zone?: "Z0" | "Z1" | "Z2" | "Z3" | "Z4";
	cluster?: string;
	limit?: number;
	offset?: number;
	wave_id?: string;
};
export type VaultScorecardQuery = {
	wave_id?: string;
	status?: T.ScorecardCheckRow["status"];
	gate?: string;
	q?: string;
	limit?: number;
	offset?: number;
};
export type VaultConstraintsQuery = {
	wave_id?: string;
	kind?: T.ConstraintKind;
	domain?: T.ConstraintDomain;
	severity?: T.ConstraintSeverity;
	entity?: string;
	q?: string;
	include_commitments?: boolean;
	limit?: number;
	offset?: number;
};
export type VaultScoreQuery = {
	wave_id?: string;
	pillar?: T.PillarId;
	entity?: string;
	ignore_waivers?: boolean;
	limit?: number;
	offset?: number;
};
export type VaultRunPreviewQuery = {
	zone?: T.VaultZoneId;
	q?: string;
	limit?: number;
	offset?: number;
	focusEntity?: string;
	max_inline_bytes?: number;
	signal?: S;
};
export type ModelingDecisionsQuery = {
	status?: T.ModelingDecisionStatus;
	wave_id?: string;
};

const sub = (pid: string, t: string, x?: Record<string, string>) =>
	br(t, x ? { project_id: pid, ...x } : { project_id: pid });

export function createVisibilityApi(apiRequest: ReqFn) {
	const g = <O>(u: string, s?: S, query?: Q) =>
		apiRequest<O>(u, { query, signal: s });
	const p = <O>(
		u: string,
		body?: unknown,
		s?: S,
		method: "POST" | "PATCH" = "POST",
	) => apiRequest<O>(u, { method, body, signal: s });

	return {
		patchProjectSettings: (pid: string, b: ProjectSettingsPatchReq, s?: S) =>
			p<ProjectState>(sub(pid, R.projectSettings), b, s, "PATCH"),
		listTablesIndexPage: (
			pid: string,
			query: TablesIndexPageQuery = {},
			s?: S,
		) =>
			g<T.TableIndexPageResp>(sub(pid, R.tablesIndex), s, {
				...query,
				limit: query.limit ?? 50,
				offset: query.offset ?? 0,
			}),
		getOntologyGlossary: (pid: string, s?: S) =>
			g<T.OntologyGlossaryResp>(sub(pid, R.ontologyGlossary), s),
		bootstrapGlossary: (
			pid: string,
			b: T.GlossaryBootstrapReq = { mode: "cold_start" },
			s?: S,
		) =>
			p<T.GlossaryDraftBundle | T.GlossaryPatchProposal>(
				sub(pid, R.ontologyGlossaryBootstrap),
				b,
				s,
			),
		approveGlossary: (
			pid: string,
			b: T.GlossaryApproveReq,
			expectedSha256?: string,
			s?: S,
		) =>
			apiRequest<T.GlossaryApproveResp>(sub(pid, R.ontologyGlossaryApprove), {
				method: "POST",
				body: b,
				signal: s,
				headers: expectedSha256 ? { "If-Match": expectedSha256 } : undefined,
			}),
		rejectGlossary: (
			pid: string,
			b: T.GlossaryRejectReq,
			expectedSha256?: string,
			s?: S,
		) =>
			apiRequest<T.GlossaryDraftBundle | T.GlossaryPatchProposal>(
				sub(pid, R.ontologyGlossaryReject),
				{
					method: "POST",
					body: b,
					signal: s,
					headers: expectedSha256 ? { "If-Match": expectedSha256 } : undefined,
				},
			),
		confirmGlossary: (pid: string, b: T.GlossaryConfirmReq, s?: S) =>
			p<T.PinnedGlossaryRevision>(sub(pid, R.ontologyGlossaryConfirm), b, s),
		getOntologyAccountability: (
			pid: string,
			waveIdOrQuery?: string | AccountabilityQuery,
			s?: S,
		) => {
			const query =
				typeof waveIdOrQuery === "string"
					? { wave_id: waveIdOrQuery }
					: waveIdOrQuery;
			return g<T.ColumnAccountabilityResp>(
				sub(pid, R.ontologyAccountability),
				s,
				query,
			);
		},
		previewOntologyAccountability: (
			pid: string,
			b: T.OntologyAccountabilityPreviewReq,
			s?: S,
			query?: AccountabilityQuery,
		) =>
			apiRequest<T.ColumnAccountabilityResp>(
				sub(pid, R.ontologyAccountability),
				{
					method: "POST",
					body: b,
					signal: s,
					query,
				},
			),
		listOntologyConcepts: (pid: string, query: ConceptListQuery = {}, s?: S) =>
			g<T.OntologyConceptsPageResp>(sub(pid, R.ontologyConcepts), s, query),
		getOntologyConceptDetail: (pid: string, conceptUri: string, s?: S) =>
			g<T.OntologyConceptDetailResp>(
				`/api/v1/projects/${encodeURIComponent(pid)}/ontology/concepts/${conceptUri.split("/").map(encodeURIComponent).join("/")}`,
				s,
			),
		getVaultStatus: (
			pid: string,
			query: { run_id?: string; holds_only?: boolean } = {},
			s?: S,
		) => g<T.VaultStatusResp>(sub(pid, R.vaultStatus), s, query),
		listVaultEntities: (pid: string, query: VaultEntitiesQuery = {}, s?: S) =>
			g<T.VaultEntitiesPageResp>(sub(pid, R.vaultEntities), s, query),
		getVaultEntityDetail: (
			pid: string,
			entityName: string,
			query: { dialect?: string; wave_id?: string } = {},
			s?: S,
		) =>
			g<T.VaultEntityDetailResp>(
				sub(pid, R.vaultEntityDetail, { entity_name: entityName }),
				s,
				query,
			),
		getVaultLineage: (pid: string, query: VaultLineageQuery = {}, s?: S) =>
			g<T.VaultLineageResp>(sub(pid, R.vaultLineage), s, query),
		getVaultScorecard: (pid: string, query: VaultScorecardQuery = {}, s?: S) =>
			g<T.VaultScorecardResp>(sub(pid, R.vaultScorecard), s, query),
		getVaultConstraints: (
			pid: string,
			query: VaultConstraintsQuery = {},
			s?: S,
		) => g<T.VaultConstraintsResp>(sub(pid, R.vaultConstraints), s, query),
		getVaultScore: (pid: string, query: VaultScoreQuery = {}, s?: S) =>
			g<T.VaultScoreResp>(sub(pid, R.vaultScore), s, query),
		postPreSealBrief: (
			pid: string,
			req: Partial<T.PreSealBriefReq> = {},
			s?: S,
		): Promise<T.PreSealBriefResp> =>
			p<T.PreSealBriefResp>(
				sub(pid, R.vaultScoreBrief),
				{ force_refresh: false, ...req },
				s,
			),
		postHorizonRatify: (
			pid: string,
			req: T.HorizonActionReq,
			s?: S,
		): Promise<T.HorizonAssumptionSpec> =>
			p<T.HorizonAssumptionSpec>(sub(pid, R.vaultHorizonRatify), req, s),
		runSampleProof: (pid: string, b: T.SampleProofReq, s?: S) =>
			p<T.SampleProofResp>(sub(pid, R.vaultSampleProof), b, s),
		getVaultRunPreview: (
			projectId: string,
			runId: string,
			opts: VaultRunPreviewQuery = {},
		): Promise<T.VaultRunPreviewResp> => {
			const { signal, focusEntity, ...rest } = opts;
			return g<T.VaultRunPreviewResp>(
				sub(projectId, R.runPreview, { rid: runId }),
				signal,
				{
					...rest,
					focus_entity: focusEntity,
				},
			);
		},
		listModelingDecisions: (
			pid: string,
			query: ModelingDecisionsQuery = {},
			s?: S,
		) =>
			g<T.ModelingDecisionsListResp>(sub(pid, R.modelingDecisions), s, query),
		createModelingDecision: (
			pid: string,
			req: T.ModelingDecisionCreateReq,
			s?: S,
		) => p<T.ProjectModelingDecision>(sub(pid, R.modelingDecisions), req, s),
		patchModelingDecision: (
			pid: string,
			decisionId: string,
			req: T.ModelingDecisionPatchReq,
			s?: S,
		) =>
			p<T.ProjectModelingDecision>(
				sub(pid, R.modelingDecisionDetail, { decision_id: decisionId }),
				req,
				s,
				"PATCH",
			),
	};
}
